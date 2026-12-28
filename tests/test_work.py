"""`ws work` self-checks — the WS-WORK-IMPL checklist.

Real git in tmp_path (worktrees, identity stamping, push) + a faked `bd`. The test seam:
work.py shells out to `bd` ONLY through `ws.work.run`, so we patch that one symbol to fake
Beads while every git/worktree op runs for real. Non-`bd` calls (the validation command in
`check`) delegate to the real runner.
"""

from __future__ import annotations

import contextlib
import copy
import datetime
import io
import json
import os
import re
import shlex
import shutil
import sys
import time
from collections import namedtuple
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import typer
from typer.testing import CliRunner

from beadhive import bd as bd_mod
from beadhive import (
    bd_cli,
    claim_authority,
    cli,
    config,
    config_store,
    ghpr,
    git_linkage,
    host,
    identity,
    otel,
    plan,
    private_paths,
    registry,
    selective_validation,
    validation_ledger,
    validation_records,
    work,
    work_group,
    work_logic,
    work_show,
    worktree,
    worktree_merge,
    write_policy,
)
from beadhive.modules.work.domain.impact import AttestKey, ImpactReceipt, KeyEvidence
from beadhive.run import run as real_run
from harness.git_quiet import QUIET_GIT_SETTINGS, quiet_git_env
from harness.processes import process_context
from harness.tree_templates import TreeTemplates, copy_tree, tree_digest, worker_templates
from harness.validation_state import age as age_verdict

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

# Stripped of GIT_*, then given back the quiet-maintenance settings: the template repos are built
# and copied under this env, so no detached `gc --auto` may hold maintenance.lock (bh-i2olnd).
_CLEAN_ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    **quiet_git_env(),
}
_CP = namedtuple("CP", "returncode stdout stderr")


@pytest.fixture(autouse=True)
def _minted_host_identity():
    """Merge-slot holder tokens + verify-dir/validation-ledger markers key on `host.host_id()`
    (bh-ytbb.4) — mint `host.yaml` up front, same as `bh config init` does in real use, since
    the shared `_sandbox_bh_home` fixture (tests/conftest.py) only seeds `config.yaml`."""
    host.mint_if_needed()


CONFIG_YAML = """\
providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
  identity: {mode: agent, name: "dev/default", email: "agents@test.dev"}
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: personal}
"""

CONFIG_YAML_PR = """\
providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
  landing: pr
  identity: {mode: agent, name: "dev/default", email: "agents@test.dev"}
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: personal}
"""

CONFIG_YAML_EXTERNAL = """\
providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
  identity: {mode: agent, name: "dev/default", email: "agents@test.dev"}
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: external,
     upstream: "otherorg/myrepo"}
"""

CONFIG_YAML_NO_STATIC_NAME = """\
providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
  identity: {mode: agent, email: "agents@test.dev"}
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: personal}
"""

CONFIG_YAML_WITH_UNION = """\
providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
  identity: {mode: agent, name: "dev/default", email: "agents@test.dev"}
  conflict:
    union_globs: ["notes.txt"]
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: personal}
"""


def _git(*args, cwd):
    return real_run(["git", *args], cwd=str(cwd), check=True, capture=True, env=_CLEAN_ENV)


def _cfg_get(wt, key):
    cmd = ["git", "config", "--get", key]
    r = real_run(cmd, cwd=str(wt), check=False, capture=True, env=_CLEAN_ENV)
    return (r.stdout or "").strip()


def _commit(wt, msg, fname="change.txt"):
    (Path(wt) / fname).write_text(msg)
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", msg, cwd=wt)


# ---- fake bd ---------------------------------------------------------------


class FakeBd:
    """Stand-in for the `bd` CLI. Records calls; mutates in-memory bead + state stores.
    Anything that isn't a `bd` invocation is delegated to the real subprocess runner."""

    def __init__(self):
        self.beads = {}  # id -> {"id","title","status","assignee","description",...}
        self.states = {}  # id -> {dimension: value}
        self.gates = []  # [{"id","status","description"}] — review gates blocking a bead
        self.swarms = []  # [{"id","epic_id","status"}] — swarm orchestration beads (bh-7tno)
        self.calls = []  # (actor, [args]) for every bd call
        # `bd dolt push/pull` results (bh-dw3e.6 state push/pull) — success by default; tests
        # override to simulate a no-remote hive or a real push/pull failure.
        self.dolt_push_rc = 0
        self.dolt_push_err = ""
        self.dolt_pull_rc = 0
        self.dolt_pull_err = ""
        # bh-r8el/bh-3nuo regression knobs — opt-in per bead id, empty by default so every
        # existing test's `close` keeps its old always-succeeds behavior unless it opts in.
        self.close_actor_guard = set()  # ids where a non-forced close refuses on actor mismatch
        self.close_always_fails = set()  # ids where close NEVER succeeds, even with --force
        self.close_failures = {}  # id -> number of upcoming close calls that fail
        self.dep_add_fails = set()  # (source, target, type) tuples

    def seed(self, bead_id, **fields):
        self.beads[bead_id] = {"id": bead_id, "status": "open", "assignee": "", **fields}

    def __call__(
        self,
        cmd,
        *,
        check=True,
        capture=False,
        env=None,
        cwd=None,
        text_input=None,
        timeout=None,
        tee=None,  # `check`/`clean_checkout` tee the gate log (bh-ku9n9.6) — forwarded, not faked
    ):
        if not cmd or cmd[0] != "bd":
            return real_run(
                cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input, tee=tee
            )
        # strip leading global flags: -C <dir> and --actor <name> (any order)
        args = cmd[1:]
        actor = None
        while args and args[0] in ("-C", "--actor"):
            if args[0] == "--actor":
                actor = args[1]
            args = args[2:]
        self.calls.append((actor, args))
        return self._dispatch(actor, args)

    def _dispatch(self, actor, args):
        sub = args[0] if args else ""
        if sub == "show":
            # a gate is an issue too, and `bd show` returns it
            data = self.beads.get(args[1]) or next(
                (g for g in self.gates if g["id"] == args[1]), None
            )
            return _CP(0 if data else 1, json.dumps(data) if data else "", "")
        if sub == "state":
            return _CP(0, self.states.get(args[1], {}).get(args[2], ""), "")
        if sub == "assign":
            self.beads.setdefault(args[1], {"id": args[1], "status": "open"})["assignee"] = args[2]
            return _CP(0, "", "")
        if sub == "update":
            bead = self.beads.setdefault(args[1], {"id": args[1]})
            for flag, field in (("--if-assignee", "assignee"), ("--if-status", "status")):
                if flag in args and (bead.get(field) or "") != args[args.index(flag) + 1]:
                    return _CP(13, "", "guard mismatch")
            if "--claim" in args:
                bead.update(assignee=actor, status="in_progress")
            if "--status" in args:
                bead["status"] = args[args.index("--status") + 1]
            if "--assignee" in args:
                bead["assignee"] = args[args.index("--assignee") + 1]
            if "--add-label" in args:
                label = args[args.index("--add-label") + 1]
                bead.setdefault("labels", []).append(label)
                if label.startswith("review:"):
                    self.states.setdefault(args[1], {})["review"] = label.split(":", 1)[1]
            if "--set-metadata" in args:
                # Mirrors real `bd update --set-metadata k=v`: a flat shallow-merge into
                # `metadata`, value stored verbatim as a string (bh-1b0rc.1's contract doc).
                kv = args[args.index("--set-metadata") + 1]
                key, _, val = kv.partition("=")
                bead.setdefault("metadata", {})[key] = val
            return _CP(0, "", "")
        if sub == "set-state":
            dim, _, val = args[2].partition("=")
            self.states.setdefault(args[1], {})[dim] = val
            return _CP(0, "", "")
        if sub == "close":
            bead_id = args[1]
            if self.close_failures.get(bead_id, 0):
                self.close_failures[bead_id] -= 1
                return _CP(1, "", f"cannot close {bead_id}: simulated transient failure")
            if bead_id in self.close_always_fails:
                return _CP(1, "", f"cannot close {bead_id}: simulated permanent failure")
            bead = self.beads.setdefault(bead_id, {"id": bead_id})
            forced = "--force" in args
            open_blockers = [
                d["id"]
                for d in bead.get("dependencies") or []
                if d.get("dependency_type") == "blocks" and d.get("status") != "closed"
            ]
            if open_blockers and not forced:  # mirrors bd: refuses unless --force (bh-4scqlp)
                return _CP(
                    1,
                    "",
                    f"cannot close blocked issue {bead_id} is blocked by "
                    f"{', '.join(open_blockers)} (use --force)",
                )
            if bead_id in self.close_actor_guard and not forced:
                assignee = bead.get("assignee") or ""
                if assignee and actor != assignee:
                    return _CP(
                        1,
                        "",
                        f'cannot close {bead_id}: assignee is "{assignee}", actor is '
                        f'"{actor}"; reclaim or use --force to override',
                    )
            bead["status"] = "closed"
            if "--reason" in args:
                bead["close_reason"] = args[args.index("--reason") + 1]
            return _CP(0, "", "")
        if sub == "reopen":
            bead = self.beads.setdefault(args[1], {"id": args[1]})
            bead["status"] = "open"
            bead["close_reason"] = ""
            return _CP(0, "", "")
        if sub == "list":
            if "--id" in args:
                wanted = args[args.index("--id") + 1].split(",")
                rows = []
                for bead_id in wanted:
                    if bead_id not in self.beads:
                        continue
                    row = dict(self.beads[bead_id])
                    labels = list(row.get("labels") or [])
                    labels += [
                        f"{dimension}:{value}"
                        for dimension, value in self.states.get(bead_id, {}).items()
                        if value
                    ]
                    row["labels"] = labels
                    rows.append(row)
                return _CP(0, json.dumps(rows), "")
            if "--parent" in args:
                parent = args[args.index("--parent") + 1]
                kids = [b for b in self.beads.values() if b.get("parent") == parent]
                return _CP(0, json.dumps(kids), "")
            rows = list(self.beads.values())
            if "--status" in args:
                want = set(args[args.index("--status") + 1].split(","))
                rows = [b for b in rows if b.get("status") in want]
            if "--label" in args:
                lbl = args[args.index("--label") + 1]
                rows = [b for b in rows if lbl in (b.get("labels") or [])]
            return _CP(0, json.dumps(rows), "")
        if sub == "dep" and args[1:2] == ["add"]:
            source, target = args[2], args[3]
            relation_type = args[args.index("-t") + 1] if "-t" in args else "blocks"
            if (source, target, relation_type) in self.dep_add_fails:
                return _CP(1, "", "simulated dependency failure")
            deps = self.beads.setdefault(source, {"id": source}).setdefault("dependencies", [])
            edge = {"depends_on_id": target, "type": relation_type}
            if edge not in deps:
                deps.append(edge)
            return _CP(0, "", "")
        if sub == "dep" and args[1:2] == ["remove"]:
            source, target = args[2], args[3]
            bead = self.beads.setdefault(source, {"id": source})
            bead["dependencies"] = [
                dep
                for dep in bead.get("dependencies", [])
                if str(dep.get("depends_on_id") or "") != target
            ]
            return _CP(0, "", "")
        if sub == "label" and len(args) >= 4 and args[1] == "add":
            bead = self.beads.setdefault(args[2], {"id": args[2]})
            labels = list(bead.get("labels") or [])
            if args[3] not in labels:  # additive + idempotent, mirroring `bd label add`
                labels.append(args[3])
            bead["labels"] = labels
            return _CP(0, "", "")
        if sub == "label" and len(args) >= 4 and args[1] == "remove":
            bead = self.beads.setdefault(args[2], {"id": args[2]})
            bead["labels"] = [x for x in (bead.get("labels") or []) if x != args[3]]
            return _CP(0, "", "")
        if sub == "swarm":
            if args[1:2] == ["list"]:
                return _CP(0, json.dumps({"swarms": self.swarms}), "")
            return _CP(0, "", "")
        if sub == "gate":
            return self._gate(args[1:])
        if sub == "merge-slot":
            return _CP(0, "", "")  # acquire/release/check always succeed in the fake
        if sub == "comments":
            return _CP(0, "ok" if args[1:2] == ["add"] else "[]", "")
        if sub == "dolt":
            return self._dolt(args[1:])
        return _CP(0, "", "")

    def _dolt(self, args):
        """`bd dolt commit/push/pull` (the Engine.push_state/pull_state seam, bh-dw3e.6) —
        `commit` always succeeds (its result is never checked, matching `BdEngine.push_state`);
        `push`/`pull` return the configurable canned result so tests can simulate a no-remote
        hive or a genuine failure."""
        op = args[0] if args else ""
        if op == "push":
            return _CP(self.dolt_push_rc, "", self.dolt_push_err)
        if op == "pull":
            return _CP(self.dolt_pull_rc, "", self.dolt_pull_err)
        return _CP(0, "", "")

    def _gate(self, args):
        op = args[0] if args else ""
        if op == "create":
            bead = args[args.index("--blocks") + 1] if "--blocks" in args else ""
            reason = args[args.index("--reason") + 1] if "--reason" in args else ""
            gtype = args[args.index("--type") + 1] if "--type" in args else "human"
            await_id = args[args.index("--await-id") + 1] if "--await-id" in args else ""
            # Mirror real `bd gate` shape: description carries the reason (so `review_gates` can
            # tell a review gate from a kickoff one) and the gate records its await_type.
            self.gates.append(
                {
                    "id": f"g{len(self.gates)}",
                    "status": "open",
                    "description": f"blocks {bead}\n\nReason: {reason}",
                    "await_type": gtype,
                    "await_id": await_id,
                }
            )
            # Mirror bd's create-then-wire order: the gate bead exists, but the blocking dep
            # onto an EPIC is refused (beads 1.1.0: "epics can only block other epics").
            if self.beads.get(bead, {}).get("issue_type") == "epic":
                err = "Error: adding blocking dependency: epics can only block other epics"
                return _CP(1, "", err)
            return _CP(0, "", "")
        if op == "list":
            # Mirror bd's default result window (bh-pwi2): `bd gate list` caps at --limit 50
            # unless --limit 0, and older gates fall out of the window first.
            limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 50
            window = self.gates if limit == 0 else self.gates[-limit:]
            return _CP(0, json.dumps(window), "")
        if op == "resolve":
            for g in self.gates:
                if g["id"] == args[1]:
                    g["status"] = "closed"
                    g["close_reason"] = (
                        args[args.index("--reason") + 1] if "--reason" in args else ""
                    )
            return _CP(0, "", "")
        return _CP(0, "", "")

    def approve(self, bead):
        """Reviewer approves: resolve every open gate blocking `bead` (mirrors gate resolve)."""
        for g in self.gates:
            if g["status"] == "open" and bead in g["description"]:
                g["status"] = "closed"
                g["close_reason"] = "approved by review/test"

    def resolve_review(self, bead, close_reason="approved by review/test"):
        """A reviewer's approve, reduced to its gate effect: resolve only `bead`'s open REVIEW
        gates (anchored id match), leaving security/kickoff/ad-hoc gates standing. The approve
        verb itself is covered by beadhive-core and tests/test_work_review_shell.py."""
        for g in self.gates:
            desc = g["description"]
            if (
                g["status"] == "open"
                and bd_mod.names_bead(desc, bead)
                and work_logic.is_review_gate_desc(desc)
            ):
                g["status"] = "closed"
                g["close_reason"] = close_reason

    def bounce(self, bead):
        """A reviewer's bounce, reduced to its effects: review gates resolved, state recorded."""
        self.resolve_review(bead, close_reason="changes requested by review/test")
        self.states.setdefault(bead, {})["review"] = "changes-requested"

    def did(self, *needles):
        """True iff some recorded call's args contain all needle tokens."""
        return any(all(n in args for n in needles) for _actor, args in self.calls)


# ---- fixtures --------------------------------------------------------------


class _NoFindingsBuildVerifier:
    """A BuildVerifier that reports a clean build. Satisfies the plugin port; spawns nothing."""

    def verify(self, repo):
        return ()


@pytest.fixture
def fake_build_verifier(monkeypatch):
    """Inject a fake ``BuildVerifierProvider`` at the doctor's build-verify seam (bh-um0rg).

    ``doctor._data_build_verify`` keys on ``Path.cwd()``; a real verifier (once ~13 s per
    ``doctor_payload``) is
    incidental to every doctor test that is not about build verification. Plugin discovery stays
    real; only the provider the discovered owner resolves to is replaced, through the existing
    ``providers=`` parameter of ``collect_build_verify_diagnostics``.
    """
    from beadhive import doctor
    from beadhive.bootstrap import build_verify

    fake = build_verify.BuildVerifierProvider(
        "turbo", lambda _selectors: _NoFindingsBuildVerifier()
    )
    real = doctor.collect_build_verify_diagnostics

    def _with_fake(repo, attest, **kwargs):
        return real(repo, attest, **{**kwargs, "providers": (fake,)})

    monkeypatch.setattr(doctor, "collect_build_verify_diagnostics", _with_fake)


def _base_hive(templates: TreeTemplates) -> None:
    """Capture the hive's repository and bare remote, built with real git once per worker.

    `remote add` is the one path-bearing step, so it runs per test against the copied remote."""
    live = templates.reset_live()
    main = live / "ws" / "github" / "myorg" / "myrepo"
    main.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=main)
    _git("config", "user.email", "human@example.com", cwd=main)
    _git("config", "user.name", "human", cwd=main)
    (main / "README.md").write_text("# x\n")
    _git("add", "-A", cwd=main)
    _git("commit", "-qm", "chore: init", cwd=main)
    _git("init", "-q", "--bare", str(live / "remote.git"), cwd=live)
    templates.capture("base")


@pytest.fixture
def hive(tmp_path, monkeypatch, tmp_path_factory):
    templates = worker_templates(tmp_path_factory, "work-hive")
    if "base" not in templates:
        _base_hive(templates)
    templates.restore("base", into=tmp_path)
    ws_root = tmp_path / "ws"
    main = ws_root / "github" / "myorg" / "myrepo"
    remote = tmp_path / "remote.git"
    _git("remote", "add", "origin", str(remote), cwd=main)

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(CONFIG_YAML)
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    monkeypatch.setenv("WS_WORKTREES", str(tmp_path / "wts"))
    monkeypatch.setenv("WS_CONFIG", str(cfg_path))
    monkeypatch.setenv("WS_HOME", str(tmp_path / "wshome"))
    monkeypatch.delenv("WS_CREW", raising=False)
    # Isolate HOME: ws's git calls scrub GIT_CONFIG_GLOBAL and fall back to ~/.gitconfig, so an
    # empty HOME pins merge/rebase to default git behaviour (no developer rerere/diff overrides
    # leaking in) — the conflict-recovery tests must be deterministic on any machine.
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    # The process cwd is the temp tree, not the checkout (bh-xma5bg): submit's validation
    # watchdog and any git the product runs without a cwd start here, not in the real clone.
    monkeypatch.chdir(tmp_path)
    return SimpleNamespace(
        main=main,
        wts=tmp_path / "wts",
        remote=remote,
        cfg_path=cfg_path,
        root=tmp_path,
        templates=templates,
        monkeypatch=monkeypatch,
    )


def test_the_hive_fixture_runs_in_its_temp_tree(hive):
    """bh-xma5bg: submit's validation watchdog and no-cwd product git start here."""
    assert Path.cwd().resolve() == hive.root.resolve()


@pytest.fixture
def fakebd(monkeypatch):
    fb = FakeBd()
    monkeypatch.setattr(work, "run", fb)
    # bd.json uses ws.bd.run — patch it so bd.json calls (e.g. _show, review_gates, _flow_events)
    # are intercepted by the same fake instead of hitting the real bd binary.
    monkeypatch.setattr(bd_mod, "_run", fb)
    # The dispatch convention gate (assign/claim/start) reuses plan.verify_epic; neutralize it here
    # so these tests exercise dispatch mechanics, not molecule conventions. The gate's own tests
    # (test_dispatch_convention_gate_*) drive verify_epic explicitly.
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])
    return fb


# ---- fake gh (the ghpr.run seam) --------------------------------------------


class FakeGh:
    """Stand-in for the `gh` CLI behind the ghpr.run seam. Serves state-filtered canned PR rows
    for `gh pr list` and a fixed url for `gh pr create`; records every call. Tests mutate
    `self.prs` mid-test to simulate GitHub state changing (PR opened / merged)."""

    def __init__(self, prs=None, create_url="https://github.com/myorg/myrepo/pull/7"):
        self.calls = []
        self.prs = list(prs or [])
        self.create_url = create_url
        self.create_rc = 0  # set non-zero to make `gh pr create` fail

    def __call__(self, cmd, **_kw):
        self.calls.append(list(cmd))
        sub = cmd[2] if len(cmd) > 2 else ""
        if cmd[:2] == ["gh", "pr"] and sub == "create":
            if self.create_rc:
                return _CP(self.create_rc, "", "pull request create failed: GraphQL error")
            return _CP(0, self.create_url + "\n", "")
        if cmd[:2] == ["gh", "pr"] and sub == "list":
            state = cmd[cmd.index("--state") + 1].lower()
            rows = [
                p for p in self.prs if state == "all" or str(p.get("state", "")).lower() == state
            ]
            return _CP(0, json.dumps(rows[:1]), "")
        return _CP(1, "", f"unexpected gh call: {cmd}")

    def created(self):
        """The recorded `gh pr create` calls."""
        return [c for c in self.calls if len(c) > 2 and c[2] == "create"]


@pytest.fixture
def fakegh(monkeypatch):
    fg = FakeGh()
    monkeypatch.setattr(ghpr, "run", fg)
    monkeypatch.setattr(ghpr, "available", lambda: True)  # PATH-independent tests
    return fg


def _wt(hive, bead):
    return hive.wts / "github" / "myorg" / "myrepo" / bead


def _remote_has(hive, branch):
    cmd = ["git", "branch", "--list", branch]
    out = real_run(cmd, cwd=str(hive.remote), check=False, capture=True, env=_CLEAN_ENV).stdout
    return bool((out or "").strip())


def _enable_validation_bypass(hive):
    text = hive.cfg_path.read_text().replace(
        "prefix: mr, kind: personal}",
        "prefix: mr, kind: personal, work: {validation_bypass: true}}",
    )
    hive.cfg_path.write_text(text)
    config_store.clear_load_cache()


def _enable_test_attest_catalog(hive, log: Path):
    """Enable two active keys plus one disabled key whose commands are cheap and observable."""
    alpha = json.dumps(f"sh -c 'echo alpha >> {log}'")
    beta = json.dumps(f"sh -c 'echo beta >> {log}'")
    paused = json.dumps(f"sh -c 'echo paused >> {log}'")
    attest = (
        '  review_gate: "human"\n'
        "  attest:\n"
        "    impact: {backend: native-full}\n"
        "    keys:\n"
        f"      - {{name: alpha, cmd: {alpha}}}\n"
        f"      - {{name: beta, cmd: {beta}}}\n"
        f"      - {{name: paused, cmd: {paused}, enabled: false, "
        'disabled_reason: "test-only disabled key"}\n'
    )
    text = hive.cfg_path.read_text().replace('  review_gate: "human"\n', attest)
    hive.cfg_path.write_text(text)
    config_store.clear_load_cache()


class _OneAffectedGroupResolver:
    """Real receipt shape for group tests: alpha changed, beta safely carryable."""

    def __init__(self, entry):
        self.entry = entry
        self.calls = []

    def resolve(self, repo, base_rev, head_rev, keys):
        self.calls.append((repo, base_rev, head_rev, tuple(key.name for key in keys)))
        base_tree = validation_ledger.tree_of(self.entry, base_rev)
        head_tree = validation_ledger.tree_of(self.entry, head_rev)
        names = {key.name for key in keys}
        return ImpactReceipt(
            backend="test-selective",
            backend_version="1",
            base_tree=base_tree,
            head_tree=head_tree,
            changed_paths=("a.txt",),
            unowned_paths=(),
            global_inputs_hit=(),
            invalidated_keys=tuple(name for name in ("alpha",) if name in names),
            unaffected_keys=tuple(name for name in ("beta",) if name in names),
            evidence={name: KeyEvidence("test-selective") for name in names},
        )


# ---- the history guard (ponytail self-check) -------------------------------


def test_history_ok_rules():
    assert work._history_ok(2, ["feat: a", "fix(x): b"], 10)[0]
    assert not work._history_ok(0, [], 10)[0]  # nothing to submit
    assert not work._history_ok(11, ["feat: x"] * 11, 10)[0]  # too many commits
    assert not work._history_ok(1, ["wip junk"], 10)[0]  # non-conventional
    assert not work._history_ok(-1, [], 10)[0]  # base missing
    # commitizen's stock `bump:` subject (from `just bump`) is accepted (bh-n5z3.3)…
    assert work._history_ok(1, ["bump: version 0.4.1 → 0.4.2"], 10)[0]
    assert not work._history_ok(1, ["bumped stuff"], 10)[0]  # …but a non-conventional one is not


@pytest.mark.parametrize("merge_position", ["keep", "fold"])
def test_refine_plan_rejects_a_merge_commit_in_any_group(merge_position):
    """An explicit plan cannot promise to rewrite a merge commit: interactive rebase does not
    preserve that topology, so both the keep and fold forms fail during pure plan validation."""
    leaf = {
        "sha": "a" * 40,
        "short": "a" * 8,
        "parents": ["0" * 40],
        "subject": "feat: leaf",
    }
    merge = {
        "sha": "b" * 40,
        "short": "b" * 8,
        "parents": ["0" * 40, "a" * 40],
        "subject": "chore(merge): bead mr-1.1",
    }
    group = (
        {"keep": merge["sha"], "fold": [leaf["sha"]]}
        if merge_position == "keep"
        else {"keep": leaf["sha"], "fold": [merge["sha"]]}
    )

    ok, errors, _groups = work.validate_plan({"groups": [group]}, [leaf, merge])

    assert not ok
    assert any("merge commit" in error and merge_position in error for error in errors)


def test_refine_dry_run_rejects_merge_before_backup_or_rebase(
    hive, fakebd, tmp_path, monkeypatch, capsys
):
    """The CLI dry-run traverses the real plan loader but refuses a merge row before any
    safety-ref or rebase mutation can begin."""
    epic = _TEMPLATE_EPIC
    _restored_landed_children(hive, fakebd, epic, count=1)
    entry = registry.resolve_hive(config.load(), "myrepo")
    branch = f"wt/bead/epic/{epic}"
    base = worktree.base_of(entry, branch, "main")
    rows = worktree.commit_rows(entry, base, branch)
    merge = next(row for row in rows if len(row["parents"]) == 2)
    leaf = next(row for row in rows if len(row["parents"]) == 1)
    plan = tmp_path / "merge-plan.json"
    plan.write_text(
        json.dumps({"base": base, "groups": [{"keep": leaf["sha"], "fold": [merge["sha"]]}]})
    )
    before = _git("rev-parse", branch, cwd=hive.main).stdout.strip()

    monkeypatch.setattr(
        worktree,
        "backup_branch",
        lambda *_args, **_kwargs: pytest.fail("backup created before merge-plan refusal"),
    )
    monkeypatch.setattr(
        worktree,
        "rebase_squash",
        lambda *_args, **_kwargs: pytest.fail("rebase started before merge-plan refusal"),
    )

    with pytest.raises(typer.Exit):
        work.refine(
            bead=epic,
            plan=str(plan),
            autosquash=False,
            since="",
            dry_run=True,
            hive="myrepo",
        )

    assert _git("rev-parse", branch, cwd=hive.main).stdout.strip() == before
    assert not _git("branch", "--list", f"{branch}.refine-*", cwd=hive.main).stdout.strip()
    assert "merge commit" in capsys.readouterr().err


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "apply"])
def test_refine_autosquash_rejects_merge_range_before_backup_or_rebase(
    hive, fakebd, monkeypatch, capsys, dry_run
):
    """A fixup marker makes autosquash active, but an assembled epic range also contains its
    reviewed merge bubble. Both preview and apply must refuse before any topology rewrite seam."""
    epic = _TEMPLATE_EPIC
    seat = _restored_landed_children(hive, fakebd, epic, count=1)
    entry = registry.resolve_hive(config.load(), "myrepo")
    branch = f"wt/bead/epic/{epic}"
    rows = worktree.commit_rows(entry, "main", branch)
    leaf = next(row for row in rows if len(row["parents"]) == 1)
    (seat / "fixup.txt").write_text("fixup\n")
    _git("add", "fixup.txt", cwd=seat)
    _git("commit", "-q", f"--fixup={leaf['sha']}", cwd=seat)
    before = _git("rev-parse", branch, cwd=hive.main).stdout.strip()

    monkeypatch.setattr(
        worktree,
        "backup_branch",
        lambda *_args, **_kwargs: pytest.fail("backup created before autosquash refusal"),
    )
    monkeypatch.setattr(
        worktree,
        "rebase_autosquash",
        lambda *_args, **_kwargs: pytest.fail("autosquash started before merge-range refusal"),
    )

    with pytest.raises(typer.Exit):
        work.refine(
            bead=epic,
            plan="",
            autosquash=True,
            since="",
            dry_run=dry_run,
            hive="myrepo",
        )

    assert _git("rev-parse", branch, cwd=hive.main).stdout.strip() == before
    assert not _git("branch", "--list", f"{branch}.refine-*", cwd=hive.main).stdout.strip()
    assert "merge commit" in capsys.readouterr().err


def test_is_review_gate_desc_classifies_marker_forms():
    """The single review-gate selector: bh:/legacy/batch forms with a hex sha classify as review;
    an ad-hoc human gate whose reason merely starts with the word 'review' does NOT."""
    # current marker, legacy marker, and the batch form (sha directly after the marker)
    assert work_logic.is_review_gate_desc("blocks mr-1\n\nReason: bh:review 0ddba11")
    assert work_logic.is_review_gate_desc("blocks mr-1\n\nReason: review 0ddba11")
    assert work_logic.is_review_gate_desc(
        "blocks mr-1.1\n\nReason: bh:review deadbeef batch mr-1: mr-1.1, mr-1.2"
    )
    # prose negatives: a human checkpoint gate is not a review gate
    assert not work_logic.is_review_gate_desc(
        "blocks mr-1\n\nReason: review the rollout plan with ops"
    )
    assert not work_logic.is_review_gate_desc("blocks mr-1\n\nReason: kickoff mr-1")


# ---- claim -----------------------------------------------------------------


def test_claim_provisions_worktree_with_identity(hive, fakebd, monkeypatch):
    monkeypatch.setattr(host, "signing_key", lambda: "/keys/this-host.pub")
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    wt = _wt(hive, "mr-1")
    assert wt.exists()
    assert _cfg_get(wt, "user.name") == "dev/default"
    assert _cfg_get(wt, "user.email") == "agents@test.dev"
    # agent identity with no key of its own → the HOST's key, never the human's and never
    # unsigned (bh-y3lp; this line asserted `"false"` in v0.8.0 and that WAS the bug)
    assert _cfg_get(wt, "commit.gpgsign") == "true"
    assert _cfg_get(wt, "user.signingkey") == "/keys/this-host.pub"
    assert fakebd.beads["mr-1"]["status"] == "in_progress"
    assert fakebd.did("update", "mr-1", "--claim")
    assert ("dev/default", ["update", "mr-1", "--claim"]) in fakebd.calls


def test_claim_pulls_state_first(hive, fakebd):
    """bh-dw3e.6: `claim` pulls the hive's Dolt state before acting, so an assignment stamped
    from another host is seen (docs/BEADS-SYNC.md's "State push/pull wired into bh work" gap)."""
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    assert fakebd.did("dolt", "pull")


def test_claim_preview_json_reports_provisioning_and_identity_with_no_side_effects(
    hive, fakebd, capsys
):
    """`--preview --json` (bh-73rz.3): the machine-readable pre-flight an external orchestrator
    parses before committing — worktree.preview()'s contract plus the identity claim would stamp,
    with zero `bd` writes and no worktree created."""
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo", preview=True, as_json=True)

    result = json.loads(capsys.readouterr().out)
    assert result["op"] == "claim"
    assert result["bead"] == "mr-1"
    assert result["would"] == "create"
    assert result["identity"] == {
        "mode": "agent",
        "name": "dev/default",
        "email": "agents@test.dev",
        "signing_key": "",
        "sign": False,
    }
    # read-only: no worktree provisioned, no bead mutated, no write call issued
    assert not _wt(hive, "mr-1").exists()
    assert fakebd.beads["mr-1"]["status"] == "open"
    assert not fakebd.did("update", "mr-1", "--claim")


def _mol_listed(hive, epic):
    return _git("branch", "--list", f"wt/bead/epic/{epic}", cwd=hive.main).stdout.strip()


def test_claim_auto_opens_molecule_when_epic_kicked_off(hive, fakebd):
    """Kickoff relocated to the integration plane: claiming a child of a kickoff=approved epic
    lazily opens wt/bead/epic/<epic>, so the child worktree forks off the molecule (not main)."""
    fakebd.seed("mr-1.1", title="t")
    fakebd.states["mr-1"] = {"kickoff": "approved"}
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    assert _mol_listed(hive, "mr-1") != "", "claim should open the mr-1 container"


def test_assign_auto_opens_molecule_when_epic_kicked_off(hive, fakebd):
    """assign (orchestrator dispatch) also opens the container for a kicked-off epic's child."""
    fakebd.seed("mr-1.1", title="t")
    fakebd.states["mr-1"] = {"kickoff": "approved"}
    work.assign(bead="mr-1.1", to="dev/dev", as_="disp/lead", hive="myrepo")
    assert _mol_listed(hive, "mr-1") != "", "assign should open the mr-1 container"


def test_claim_no_molecule_when_epic_not_kicked_off(hive, fakebd):
    """Backward-compatible: a dotted bead whose epic was never kicked off opens no molecule branch
    — it targets main directly, exactly as before the kickoff relocation."""
    fakebd.seed("mr-2.1", title="t")  # no kickoff state on epic mr-2
    work.claim(bead="mr-2.1", as_="", hive="myrepo")
    assert _mol_listed(hive, "mr-2") == "", "no molecule branch without kickoff=approved"


# ---- container refresh ----------------------------------
#
# The container opens ONCE, on the first child's dispatch. When main advances mid-molecule,
# later children must not provision from the stale open-time base — claim/assign refresh the
# container from its integration base first (ff or merge), warning-but-provisioning on conflict.


def _kicked_off_pair(fakebd, epic="mr-1"):
    fakebd.seed(f"{epic}.1", title="t")
    fakebd.seed(f"{epic}.2", title="t")
    fakebd.states[epic] = {"kickoff": "approved"}


def test_claim_refreshes_stale_container_from_main(hive, fakebd):
    """Regression: fixes landing on main AFTER the container opened must be visible to the next
    provisioned child — the container fast-forwards to main and the child forks from it."""
    _kicked_off_pair(fakebd)
    work.claim(bead="mr-1.1", as_="", hive="myrepo")  # opens the container at main's current tip
    _commit(hive.main, "fix: landed on main mid-molecule", fname="mainfix.txt")

    work.claim(bead="mr-1.2", as_="", hive="myrepo")

    wt2 = _wt_of(hive, "mr-1.2")
    assert (wt2 / "mainfix.txt").exists(), "child must contain main's tip, not the stale base"
    main_tip = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    mol_tip = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()
    assert mol_tip == main_tip  # strictly-behind container fast-forwarded (no merge commit)


def test_claim_conflicting_container_refresh_warns_but_provisions(hive, fakebd, capsys):
    """A conflicting refresh NEVER blocks dispatch: loud warning, merge aborted (seat left
    clean), and the child still provisions from the stale base."""
    _kicked_off_pair(fakebd)
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    seat = _wt(hive, "mr-1")  # coordinator seat holds the container branch
    _commit(seat, "feat: container-side edit", fname="clash.txt")
    _commit(hive.main, "fix: main-side edit", fname="clash.txt")  # add/add conflict vs the seat
    capsys.readouterr()

    work.claim(bead="mr-1.2", as_="", hive="myrepo")  # must not raise

    err = capsys.readouterr().err
    assert "WARNING" in err and "behind" in err and "CONFLICTS" in err
    assert "rerun `bh work assign` / `bh work claim`" in err
    assert "do not merge upstream into the container by hand" in err
    assert _wt_of(hive, "mr-1.2").exists()
    assert worktree.is_clean(seat), "conflicted refresh merge must be aborted"


def test_submit_tolerates_container_refresh_merge(hive, fakebd):
    """The refresh lands on the CONTAINER (merge commit and all) — submit's history guard judges
    base..child only, so a child provisioned after a merge-refresh still submits green."""
    _kicked_off_pair(fakebd)
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    seat = _wt(hive, "mr-1")
    _commit(seat, "wip container scratch", fname="mol.txt")  # container diverges → non-ff refresh
    _commit(hive.main, "fix: landed on main mid-molecule", fname="mainfix.txt")

    work.claim(bead="mr-1.2", as_="", hive="myrepo")  # refresh = a merge commit on the container
    wt2 = _wt_of(hive, "mr-1.2")
    assert (wt2 / "mainfix.txt").exists()
    _commit(wt2, "feat: the change")

    work.submit(bead="mr-1.2", hive="myrepo")  # rejects if the refresh polluted base..child

    assert fakebd.states["mr-1.2"]["review"] == "pending"


def _child_with_refresh_merge(hive, fakebd, upstream_commits):
    """A child of a container that resolved divergence by merging the integration branch into
    itself (bh-sl7w0); main brought `upstream_commits` commits the container base lacks."""
    _kicked_off_pair(fakebd)
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    wt = _wt_of(hive, "mr-1.1")
    _commit(wt, "feat: own first", fname="own1.txt")
    for i in range(upstream_commits):
        _commit(hive.main, f"fix: upstream {i}", fname=f"up{i}.txt")
    _git(
        "merge",
        "--no-ff",
        "-q",
        "-m",
        "chore(merge): refresh wt/bead/epic/mr-1 from main",
        "main",
        cwd=wt,
    )
    return wt


def test_history_counts_only_first_parent_for_refresh_merge(hive, fakebd):
    _child_with_refresh_merge(hive, fakebd, upstream_commits=12)
    entry = registry.resolve_hive(config.load(), "myrepo")
    branch, base = "wt/bead/issue/mr-1.1", "wt/bead/epic/mr-1"
    assert worktree.history(entry, branch, base, first_parent=True)[0] == 2  # own + merge
    assert worktree.history(entry, branch, base)[0] == 2 + 12


def test_submit_passes_with_refresh_merge_of_many_upstream_commits(hive, fakebd):
    wt = _child_with_refresh_merge(hive, fakebd, upstream_commits=12)
    _commit(wt, "feat: own second", fname="own2.txt")
    work.submit(bead="mr-1.1", hive="myrepo")  # 12 upstream commits > max_commits=10
    assert fakebd.states["mr-1.1"]["review"] == "pending"


def test_submit_still_rejects_too_many_own_commits_after_refresh(hive, fakebd):
    wt = _child_with_refresh_merge(hive, fakebd, upstream_commits=3)
    for i in range(11):
        _commit(wt, f"feat: own extra {i}", fname=f"extra{i}.txt")
    with pytest.raises(typer.Exit):
        work.submit(bead="mr-1.1", hive="myrepo")
    assert "review" not in fakebd.states.get("mr-1.1", {})


def test_submit_still_rejects_nonconventional_own_commit_after_refresh(hive, fakebd):
    wt = _child_with_refresh_merge(hive, fakebd, upstream_commits=3)
    _commit(wt, "wip junk", fname="junk.txt")
    with pytest.raises(typer.Exit):
        work.submit(bead="mr-1.1", hive="myrepo")
    assert "review" not in fakebd.states.get("mr-1.1", {})


def _second_clone(hive, tmp_path):
    """A second clone of the same bare remote — lets a test advance `origin/main` independently
    of `hive.main`'s local `main`, to build a behind or diverged scenario."""
    other = tmp_path / "second-clone"
    _git("clone", "-q", str(hive.remote), str(other), cwd=tmp_path)
    _git("config", "user.email", "human@example.com", cwd=other)
    _git("config", "user.name", "human", cwd=other)
    # The bare remote's HEAD isn't set to `main` (it was never checked out there), so a plain
    # clone lands on a nonexistent-branch checkout — pin an explicit local `main` tracking
    # `origin/main`.
    _git("checkout", "-q", "-b", "main", "origin/main", cwd=other)
    return other


def test_claim_refreshes_container_when_local_main_is_strictly_ahead_of_origin(
    hive, fakebd, capsys
):
    """Lands accumulate on local main before an eventual push — local main strictly ahead of
    origin/main (tracked is an ancestor of local) is the normal, safe, fast-forward-publishable
    case, so refresh must PROCEED rather than being refused."""
    _kicked_off_pair(fakebd)
    _git("push", "-u", "-q", "origin", "main", cwd=hive.main)
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    seat = _wt(hive, "mr-1")
    _commit(seat, "feat: container-side work", fname="container.txt")
    _commit(hive.main, "fix: local-only land ahead of origin", fname="mainfix.txt")
    capsys.readouterr()

    work.claim(bead="mr-1.2", as_="", hive="myrepo")

    assert "diverges" not in capsys.readouterr().err
    assert (_wt_of(hive, "mr-1.2") / "mainfix.txt").exists(), (
        "refresh must pick up the local-only land, not refuse it"
    )


def test_claim_refuses_refresh_when_local_main_is_behind_origin(hive, fakebd, capsys, tmp_path):
    """Local main missing commits present on origin (tracked is NOT an ancestor of local) is a
    real hazard — it must still refuse, exactly as before."""
    _kicked_off_pair(fakebd)
    _git("push", "-u", "-q", "origin", "main", cwd=hive.main)
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    seat = _wt(hive, "mr-1")
    _commit(seat, "feat: container-side work", fname="container.txt")

    other = _second_clone(hive, tmp_path)
    _commit(other, "fix: landed on origin from elsewhere", fname="originfix.txt")
    _git("push", "-q", "origin", "main", cwd=other)
    _git("fetch", "-q", "origin", cwd=hive.main)  # advances origin/main tracking ref only
    before = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()
    capsys.readouterr()

    work.claim(bead="mr-1.2", as_="", hive="myrepo")

    assert "diverges from remote-tracking ref origin/main" in capsys.readouterr().err
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == before
    assert not (_wt_of(hive, "mr-1.2") / "originfix.txt").exists()


def test_claim_refuses_refresh_when_local_main_diverged_from_origin(hive, fakebd, capsys, tmp_path):
    """Local main and origin/main each carry a commit the other lacks — true divergence (neither
    is an ancestor of the other) is a real hazard, so it must still refuse."""
    _kicked_off_pair(fakebd)
    _git("push", "-u", "-q", "origin", "main", cwd=hive.main)
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    seat = _wt(hive, "mr-1")
    _commit(seat, "feat: container-side work", fname="container.txt")

    other = _second_clone(hive, tmp_path)
    _commit(other, "fix: landed on origin from elsewhere", fname="originfix.txt")
    _git("push", "-q", "origin", "main", cwd=other)
    _git("fetch", "-q", "origin", cwd=hive.main)  # origin/main now holds a commit local lacks
    # local main also diverges with its own commit
    _commit(hive.main, "fix: local only integration work", fname="mainfix.txt")
    before = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()
    capsys.readouterr()

    work.claim(bead="mr-1.2", as_="", hive="myrepo")

    assert "diverges from remote-tracking ref origin/main" in capsys.readouterr().err
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == before
    assert not (_wt_of(hive, "mr-1.2") / "mainfix.txt").exists()
    assert not (_wt_of(hive, "mr-1.2") / "originfix.txt").exists()


def test_claim_as_flag_overrides_identity(hive, fakebd):
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="dev/alice", hive="myrepo")
    assert _cfg_get(_wt(hive, "mr-1"), "user.name") == "dev/alice"
    assert ("dev/alice", ["update", "mr-1", "--claim"]) in fakebd.calls


def test_claim_twice_reattaches(hive, fakebd):
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    work.claim(bead="mr-1", as_="", hive="myrepo")  # no exception
    assert _wt(hive, "mr-1").exists()


def test_claim_reattach_reports_init_rule_drift_without_running_new_rule(hive, fakebd, capsys):
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    wt = _wt(hive, "mr-1")
    (wt / "wip.txt").write_text("in progress")
    hive.cfg_path.write_text(
        CONFIG_YAML
        + """\
worktrees:
  init:
    - {run: "touch changed.marker"}
"""
    )
    capsys.readouterr()

    work.claim(bead="mr-1", as_="", hive="myrepo")

    assert (wt / "wip.txt").read_text() == "in progress"
    assert not (wt / "changed.marker").exists()
    err = capsys.readouterr().err
    assert "worktree init rules changed" in err
    assert f'bh wt init "{wt}"' in err


def test_structured_claim_result_is_silent_and_distinguishes_reattach(hive, fakebd, capsys):
    """The composite-facing core returns the full envelope without the CLI brief/renderer."""
    fakebd.seed("mr-1", title="t")
    first = work._claim_single_bead(config.load(), "myrepo", "mr-1", "")
    assert capsys.readouterr().out == ""
    assert first.actor == "dev/default"
    assert first.disposition == "claimed"
    assert first.bead["assignee"] == first.actor
    assert first.worktree == _wt(hive, "mr-1")
    second = work._claim_single_bead(config.load(), "myrepo", "mr-1", "")
    assert second.disposition == "reattached"
    assert second.bead["assignee"] == second.actor == first.actor


def test_claim_reattaches_assembled_epic_and_reissues_missing_epoch_record(
    hive, fakebd, monkeypatch
):
    """An assembled epic is already authorized work, not a fresh dispatch to revalidate.

    This is the production recovery shape: the dispatcher still owns the in-progress epic,
    every child is closed/merged, and the worktree-local claim record is absent.  Reattachment
    must refresh identity and mint the live epoch without asking planning to rediscover work in
    an intentionally empty active-child projection.
    """
    actor = "disp/lead"
    fakebd.seed(
        "mr-epic",
        title="assembled",
        issue_type="epic",
        status="in_progress",
        assignee=actor,
    )
    fakebd.seed(
        "mr-epic.1",
        title="done",
        parent="mr-epic",
        status="closed",
        close_reason="merged",
    )
    cfg = config.load()
    entry, target, branch = worktree.ensure(cfg, "myrepo", "mr-epic", kind="epic")
    authority = claim_authority.get_authority(config.claim_authority(cfg, entry))
    assert authority.read(target) is None

    def unexpected_fresh_dispatch(*_args, **_kwargs):
        raise AssertionError("same-actor reattachment must not run fresh dispatch conventions")

    monkeypatch.setattr(plan, "verify_epic", unexpected_fresh_dispatch)
    monkeypatch.setattr(work, "_maybe_open_molecule", unexpected_fresh_dispatch)
    monkeypatch.setattr(work, "_claim_fence", lambda *_args: ("host-current", 37))

    result = work._claim_single_bead(cfg, "myrepo", "mr-epic", actor)

    assert result.disposition == "reattached"
    assert result.worktree == target
    assert result.branch == branch
    assert _cfg_get(target, "user.name") == actor
    assert not fakebd.did("update", "mr-epic", "--claim")
    record = authority.read(target)
    assert record is not None
    assert (record.bead, record.seat, record.host_id, record.epoch) == (
        "mr-epic",
        actor,
        "host-current",
        37,
    )


@pytest.mark.parametrize(
    ("status", "assignee", "actor"),
    [
        ("closed", "disp/lead", "disp/lead"),
        ("in_progress", "disp/other", "disp/lead"),
        ("in_progress", "dev/wrong-seat", "dev/wrong-seat"),
    ],
    ids=("closed", "other-actor", "wrong-seat"),
)
def test_claim_reattach_preserves_authorization_guards_before_dispatch_policy(
    hive, fakebd, monkeypatch, status, assignee, actor
):
    fakebd.seed(
        "mr-epic",
        title="guarded",
        issue_type="epic",
        status=status,
        assignee=assignee,
    )

    def unexpected_convention_check(*_args, **_kwargs):
        raise AssertionError("authorization guards must refuse before dispatch policy")

    monkeypatch.setattr(plan, "verify_epic", unexpected_convention_check)
    with pytest.raises(typer.Exit):
        work._claim_single_bead(config.load(), "myrepo", "mr-epic", actor)
    assert not _wt(hive, "mr-epic").exists()
    assert not fakebd.did("update", "mr-epic", "--claim")


def test_fresh_claim_still_refuses_a_malformed_epic(hive, fakebd, monkeypatch):
    fakebd.seed("mr-epic", title="fresh", issue_type="epic")
    monkeypatch.setattr(plan, "verify_epic", _malformed("mr-epic: no active work issues"))

    with pytest.raises(typer.Exit):
        work._claim_single_bead(config.load(), "myrepo", "mr-epic", "disp/lead")

    assert fakebd.beads["mr-epic"]["status"] == "open"
    assert fakebd.beads["mr-epic"]["assignee"] == ""
    assert not _wt(hive, "mr-epic").exists()
    assert not fakebd.did("update", "mr-epic", "--claim")


def test_claim_signing_config_when_key_set(hive, fakebd, monkeypatch):
    monkeypatch.setattr(
        config,
        "work_identity",
        lambda cfg, entry, actor="": {
            "mode": "agent",
            "name": "dev/signer",
            "email": "s@test.dev",
            "signing_key": "/keys/x.pub",
            "sign": True,
        },
    )
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    wt = _wt(hive, "mr-1")
    assert _cfg_get(wt, "gpg.format") == "ssh"
    assert _cfg_get(wt, "commit.gpgsign") == "true"
    assert _cfg_get(wt, "user.signingkey") == "/keys/x.pub"


def test_claim_supervised_leaves_identity(hive, fakebd, monkeypatch):
    monkeypatch.setattr(
        config,
        "work_identity",
        lambda cfg, entry, actor="": {
            "mode": "supervised",
            "name": None,
            "email": None,
            "signing_key": None,
            "sign": False,
        },
    )
    # An empty `as_` + no static identity.name falls through to identity.resolve_actor's ambient
    # fallback ($BH_DEV/$WS_DEV, then `git config user.name` in the REAL process cwd — not this
    # fixture's tmp_path repos). That reads whichever seat happens to have stamped the worktree
    # this suite is running in (dev/<name>, disp/<name>, or nothing in a plain clone), so the
    # "no ambient seat" premise this test asserts is only true by accident of where it runs
    # (bh-ku9n9.12). Pin both ambient sources the same way work_identity is pinned above: clear
    # the env fallbacks and point the git-config fallback at the fixture's own unstamped `main`
    # repo (user.name="human", set in the `hive` fixture) instead of the real cwd.
    monkeypatch.delenv("BH_DEV", raising=False)
    monkeypatch.delenv("WS_DEV", raising=False)
    monkeypatch.delenv("WS_CREW", raising=False)
    real_resolve_actor = identity.resolve_actor
    monkeypatch.setattr(
        identity,
        "resolve_actor",
        lambda explicit="", profile_name="", cwd=None: real_resolve_actor(
            explicit, profile_name, cwd=hive.main
        ),
    )
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    # No identity stamp → this checkout inherits the human's identity. Claim authority does use
    # Git's per-worktree config for its non-identity incarnation token, so assert the actual
    # isolation boundary rather than forbidding that Git-native marker outright.
    wt = _wt(hive, "mr-1")
    assert _cfg_get(wt, "user.name") == "human"
    local_name = real_run(
        ["git", "config", "--worktree", "--get", "user.name"],
        cwd=str(wt),
        check=False,
        capture=True,
        env=_CLEAN_ENV,
    )
    assert local_name.returncode != 0
    assert _cfg_get(wt, "extensions.worktreeConfig") == "true"
    assert _cfg_get(wt, "beadhive.claimIncarnation")


def test_concurrent_claims_keep_separate_identities(hive, fakebd):
    """Two beads claimed as different actors must not clobber each other's git identity."""
    fakebd.seed("mr-8", title="a")
    fakebd.seed("mr-9", title="b")
    work.claim(bead="mr-8", as_="dev/alice", hive="myrepo")
    work.claim(bead="mr-9", as_="dev/bob", hive="myrepo")
    assert _cfg_get(_wt(hive, "mr-8"), "user.name") == "dev/alice"
    assert _cfg_get(_wt(hive, "mr-9"), "user.name") == "dev/bob"


# per-crew SSH signing: each crew authors + signs as its own ledger identity, distinct from
# the human and from sibling crews. The base agent identity supplies defaults; the crews map
# layers per-crew email + signing key over it (no real keys needed — assert the git config).
CREWS_CONFIG_YAML = """\
providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
  identity:
    mode: agent
    name: "dev/default"
    email: "agents@test.dev"
    crews:
      dev/alice: {email: "alice@agents.dev", signing_key: "/keys/alice.pub", sign: true}
      dev/bob: {email: "bob@agents.dev", signing_key: "/keys/bob.pub", sign: true}
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: personal}
"""


def test_claim_stamps_per_crew_signing_identity(hive, fakebd):
    hive.cfg_path.write_text(CREWS_CONFIG_YAML)
    fakebd.seed("mr-1", title="a")
    fakebd.seed("mr-2", title="b")
    work.claim(bead="mr-1", as_="dev/alice", hive="myrepo")
    work.claim(bead="mr-2", as_="dev/bob", hive="myrepo")
    a, b = _wt(hive, "mr-1"), _wt(hive, "mr-2")

    assert _cfg_get(a, "user.name") == "dev/alice"
    assert _cfg_get(a, "user.email") == "alice@agents.dev"
    assert _cfg_get(a, "user.signingkey") == "/keys/alice.pub"
    assert _cfg_get(a, "gpg.format") == "ssh"
    assert _cfg_get(a, "commit.gpgsign") == "true"

    assert _cfg_get(b, "user.name") == "dev/bob"
    assert _cfg_get(b, "user.email") == "bob@agents.dev"
    assert _cfg_get(b, "user.signingkey") == "/keys/bob.pub"

    # distinct from each other and from the human (human@example.com, no signing key)
    assert _cfg_get(a, "user.signingkey") != _cfg_get(b, "user.signingkey")
    assert _cfg_get(a, "user.email") != _cfg_get(b, "user.email")
    assert _cfg_get(a, "user.email") != "human@example.com"


# ---- bh-y3lp: a keyless agent seat must not be pinned to UNSIGNED ------------
#
# The regression that shipped in v0.8.0: `identity.stamp`'s no-key branch wrote a
# worktree-scoped `commit.gpgsign=false`, which OVERRIDES the host's global `true`. Every
# commit made in a stamped worktree was unsigned BY CONSTRUCTION, and with
# `work.enforce_signing` defaulting off nothing local noticed — GitHub's branch rule caught it
# at push time, 31 commits later. `CREWS_CONFIG_YAML` above covers the seat that HAS its own
# key; this is the far more common seat that does not.

# Agent identity with NO per-seat key and NO crews map — the shape a fleet-level
# `work.identity.name`/`.email` produces for every seat that was never given a key.
KEYLESS_AGENT_CONFIG_YAML = """\
providers: [github]
work:
  validate_cmd: "true"
  review_gate: "human"
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
  identity:
    mode: agent
    name: "dev/default"
    email: "agents@test.dev"
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: personal}
"""


def test_a_keyless_seat_signs_with_the_hosts_key_not_unsigned(hive, fakebd, monkeypatch):
    """The third option (bh-y3lp): not the human's key under the agent's name, and not
    unsigned — the HOST's key, which is what HQ's allowed_signers already trusts."""
    monkeypatch.setattr(host, "signing_key", lambda: "/keys/this-host.pub")
    hive.cfg_path.write_text(KEYLESS_AGENT_CONFIG_YAML)
    fakebd.seed("mr-1", title="a")
    work.claim(bead="mr-1", as_="dev/nokey", hive="myrepo")
    wt = _wt(hive, "mr-1")

    assert _cfg_get(wt, "commit.gpgsign") == "true"  # NOT the v0.8.0 "false"
    assert _cfg_get(wt, "user.signingkey") == "/keys/this-host.pub"
    assert _cfg_get(wt, "gpg.format") == "ssh"
    assert _cfg_get(wt, "user.name") == "dev/nokey"  # still attributed to the seat


def test_a_host_with_no_key_of_its_own_keeps_signing_pinned_off(hive, fakebd, monkeypatch):
    """The original reasoning still holds where it applies: a host that cannot sign AS ITSELF
    must not fall back to signing with the human's key under the agent's name."""
    monkeypatch.setattr(host, "signing_key", lambda: "")
    hive.cfg_path.write_text(KEYLESS_AGENT_CONFIG_YAML)
    fakebd.seed("mr-1", title="a")
    work.claim(bead="mr-1", as_="dev/nokey", hive="myrepo")

    assert _cfg_get(_wt(hive, "mr-1"), "commit.gpgsign") == "false"


def test_an_unminted_host_yaml_is_no_key_not_a_crash(hive, fakebd, monkeypatch):
    """`stamp` runs on every claim; a host that never ran `bh config init` has no host.yaml at
    all, and that must degrade to "no key", never take the claim down with it."""

    def boom():
        raise FileNotFoundError("host.yaml not minted")

    monkeypatch.setattr(host, "signing_key", boom)
    hive.cfg_path.write_text(KEYLESS_AGENT_CONFIG_YAML)
    fakebd.seed("mr-1", title="a")
    work.claim(bead="mr-1", as_="dev/nokey", hive="myrepo")  # no raise

    assert _cfg_get(_wt(hive, "mr-1"), "commit.gpgsign") == "false"


# ---- cwd guard (A1: warn when agent edits from main clone, not worktree) ----
#
# Sub-agents share the session cwd.  Absolute paths under the hive root resolve to the main
# clone, not the worktree — so an agent that skips `cd <worktree>` silently edits the wrong
# tree.  `claim` (and `check`/`submit`) detect this and emit a prominent, copy-pasteable
# `cd` reminder so the misdirection is impossible to miss.


def test_claim_warns_when_cwd_is_main_clone(hive, fakebd, capsys, monkeypatch):
    """claim emits a WARNING with the exact cd path when cwd is the main clone."""
    fakebd.seed("mr-1", title="t")
    monkeypatch.chdir(hive.main)
    work.claim(bead="mr-1", as_="", hive="myrepo")
    err = capsys.readouterr().err
    wt = _wt(hive, "mr-1")
    assert "WARNING" in err
    assert str(wt) in err
    assert "cd" in err


def test_claim_no_warning_when_cwd_is_worktree(hive, fakebd, capsys, monkeypatch):
    """claim emits no WARNING when cwd is already the bead's worktree."""
    fakebd.seed("mr-1", title="t")
    # First claim provisions the worktree; re-claim from inside it to test the no-warning path.
    work.claim(bead="mr-1", as_="", hive="myrepo")
    wt = _wt(hive, "mr-1")
    monkeypatch.chdir(wt)
    capsys.readouterr()  # drain previous output
    work.claim(bead="mr-1", as_="", hive="myrepo")
    err = capsys.readouterr().err
    assert "WARNING" not in err


# ---- assign → claim handshake ----------------------------------------------


def test_assign_then_claim(hive, fakebd):
    fakebd.seed("mr-2", title="t")
    work.assign(bead="mr-2", to="dev/carol", as_="disp/lead", hive="myrepo")
    assert fakebd.beads["mr-2"]["status"] == "open"  # assignment is not the ack
    assert fakebd.beads["mr-2"]["assignee"] == "dev/carol"
    assert _cfg_get(_wt(hive, "mr-2"), "user.name") == "dev/carol"
    assert fakebd.did("dolt", "push")  # bh-dw3e.6: assign publishes the new state

    work.claim(bead="mr-2", as_="dev/carol", hive="myrepo")
    assert fakebd.beads["mr-2"]["status"] == "in_progress"  # claim is the ack


def test_assign_preview_json_reports_provisioning_and_to_identity_with_no_side_effects(
    hive, fakebd, capsys
):
    """`--preview --json` on assign: same contract as claim's, but the identity is `--to`'s (the
    assignee that would be stamped), not the acting orchestrator's — and nothing is written."""
    fakebd.seed("mr-2", title="t")
    work.assign(
        bead="mr-2", to="dev/carol", as_="disp/lead", hive="myrepo", preview=True, as_json=True
    )

    result = json.loads(capsys.readouterr().out)
    assert result["op"] == "assign"
    assert result["bead"] == "mr-2"
    assert result["would"] == "create"
    assert result["identity"]["name"] == "dev/carol"
    assert result["identity"]["email"] == "agents@test.dev"
    # read-only: no worktree provisioned, no bead mutated
    assert not _wt(hive, "mr-2").exists()
    assert fakebd.beads["mr-2"]["status"] == "open"
    assert fakebd.beads["mr-2"]["assignee"] == ""


# ---- seat enforcement: epic->coordinator, issue->developer ------------------
#
# The seat, orchestrator-only (bead .38) and legacy-prefix guards of assign/claim are served by
# beadhive_core.lifecycle and covered by packages/beadhive-core/tests/test_core_lifecycle_policy.py
# (bh-sy36q.1). `work_guards.seat_of` below stays shell code: `start` and `next` still use it.


def test_legacy_seat_prefixes_still_resolve():
    """Back-compat shim (bead .32): legacy coord//crew/ prefixes still resolve to the
    dispatcher/developer seats during the migration window (removed later per limn/kkke)."""
    assert work._seat_of("coord/lead") == "dispatcher"
    assert work._seat_of("crew/dev") == "developer"
    # canonical prefixes still win, and a bare human identity stays exempt ('').
    assert work._seat_of("disp/lead") == "dispatcher"
    assert work._seat_of("dev/dev") == "developer"
    assert work._seat_of("brian") == ""


def test_assign_emits_genai_dispatch_span(hive, fakebd, monkeypatch):
    """cit.5 (EXPERIMENTAL): the assign seam is the coordinator->developer dispatch — with otel on
    it emits a GenAI `invoke_agent` span carrying the brief as a droppable EVENT, not an attr."""
    fakebd.seed("mr-9", title="t", description="secret brief body — may contain PII")
    # Force otel on with a mocked, inspectable tracer/span (the SDK isn't installed in test env).
    span = MagicMock(name="span")
    cm = MagicMock(name="cm")
    cm.__enter__.return_value = span
    cm.__exit__.return_value = False
    tracer = MagicMock(name="tracer")
    tracer.start_as_current_span.return_value = cm
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(otel, "get_tracer", lambda *a, **k: tracer)
    monkeypatch.setenv("WS_GENAI_MODEL", "opus")

    work.assign(bead="mr-9", to="dev/carol", as_="disp/lead", hive="myrepo")

    # The dispatch span is the `invoke_agent {agent}`-named one (the verb-level work.assign span
    # is also opened by @trace_verb; pick the gen_ai one out of the calls).
    dispatch = [
        c
        for c in tracer.start_as_current_span.call_args_list
        if c.args and str(c.args[0]).startswith("invoke_agent")
    ]
    assert len(dispatch) == 1
    assert dispatch[0].args[0] == "invoke_agent dev/carol"
    attrs = dispatch[0].kwargs["attributes"]
    assert attrs["gen_ai.operation.name"] == "invoke_agent"
    assert attrs["gen_ai.request.model"] == "opus"
    assert attrs["gen_ai.agent.name"] == "dev/carol"
    assert attrs["bh.bead"] == "mr-9"
    # brief is an EVENT, never an attribute
    assert "secret brief body — may contain PII" not in attrs.values()
    span.add_event.assert_called_once()
    ev_name, ev_attrs = span.add_event.call_args.args
    assert ev_name == "gen_ai.user.message"
    assert ev_attrs["bh.genai.content_kind"] == "brief"
    assert ev_attrs["content"] == "secret brief body — may contain PII"


# ---- submit ----------------------------------------------------------------


def test_submit_rejects_noisy_history(hive, fakebd):
    fakebd.seed("mr-3", title="t")
    work.claim(bead="mr-3", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-3"), "wip junk")  # non-conventional subject
    with pytest.raises(typer.Exit):
        work.submit(bead="mr-3", hive="myrepo")
    assert "review" not in fakebd.states.get("mr-3", {})  # no state change
    assert not fakebd.did("set-state", "mr-3")


def test_submit_bypass_preserves_history_and_dirty_tree_guards(hive, fakebd, capsys):
    _enable_validation_bypass(hive)
    fakebd.seed("mr-bypass-guards", title="t")
    work.claim(bead="mr-bypass-guards", as_="", hive="myrepo")
    seat = _wt(hive, "mr-bypass-guards")
    _commit(seat, "wip junk")

    with pytest.raises(typer.Exit):
        work.submit(bead="mr-bypass-guards", hive="myrepo")
    assert "BYPASSED" not in capsys.readouterr().out
    assert not fakebd.did("set-state", "mr-bypass-guards")

    _git("commit", "--amend", "-qm", "feat: clean history", cwd=seat)
    (seat / "dirty.txt").write_text("uncommitted")
    with pytest.raises(typer.Exit):
        work.submit(bead="mr-bypass-guards", hive="myrepo")
    assert "BYPASSED" not in capsys.readouterr().out
    assert not fakebd.did("set-state", "mr-bypass-guards")


def test_submit_bypass_records_audit_without_green_and_keeps_review_gate(hive, fakebd, capsys):
    _enable_validation_bypass(hive)
    fakebd.seed("mr-bypass", title="t")
    work.claim(bead="mr-bypass", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-bypass"), "feat: emergency fix")

    work.submit(bead="mr-bypass", hive="myrepo")

    assert "BYPASSED validation [submit]" in capsys.readouterr().out
    assert fakebd.states["mr-bypass"]["review"] == "pending"
    assert fakebd.did("gate", "create", "--blocks", "mr-bypass")
    root = validation_records._validation_root(hive.main)
    assert list((root / "bypasses").glob("*.json"))
    assert not (root / "verdicts").exists()

    # Review approval remains a separate mandatory guard even in emergency mode.
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-bypass", hive="myrepo", rm=False, molecule=False)


def test_submit_one_shot_override_keeps_dev_claim_and_audits_human_operator(hive, fakebd, capsys):
    fakebd.seed("mr-override", title="t")
    work.claim(bead="mr-override", as_="dev/alice", hive="myrepo")
    _commit(_wt(hive, "mr-override"), "feat: emergency fix")

    work.submit(
        bead="mr-override",
        as_="dev/alice",
        hive="myrepo",
        group="",
        override_validation="gate infrastructure is broken",
        override_as="Alice Operator",
    )

    assert "BYPASSED validation [submit]" in capsys.readouterr().out
    assert fakebd.states["mr-override"]["review"] == "pending"
    audit_calls = [
        (actor, args)
        for actor, args in fakebd.calls
        if args[:3] == ["comments", "add", "mr-override"]
    ]
    assert len(audit_calls) == 1
    actor, args = audit_calls[0]
    assert actor == "Alice Operator"
    event = json.loads(args[3].removeprefix("bh:validation-override "))
    assert event["reason"] == "gate infrastructure is broken"
    assert event["phase"] == "submit"
    assert event["sha"] and event["tree"]
    root = validation_records._validation_root(hive.main)
    [record] = (root / "bypasses").glob("*.json")
    stored = json.loads(record.read_text())
    assert stored["source"] == "one-shot-operator-override"
    assert stored["actor"] == "Alice Operator"
    assert not (root / "verdicts").exists()


def test_submit_one_shot_override_rejects_agent_as_operator_after_claim_guard(hive, fakebd, capsys):
    fakebd.seed("mr-override-agent", title="t")
    work.claim(bead="mr-override-agent", as_="dev/alice", hive="myrepo")
    _commit(_wt(hive, "mr-override-agent"), "feat: emergency fix")

    with pytest.raises(typer.Exit):
        work.submit(
            bead="mr-override-agent",
            as_="dev/alice",
            hive="myrepo",
            group="",
            override_validation="gate infrastructure is broken",
            override_as="dev/alice",
        )

    assert "operator-only" in capsys.readouterr().err
    assert not fakebd.did("comments", "add", "mr-override-agent")
    assert "review" not in fakebd.states.get("mr-override-agent", {})


def test_submit_reports_network_failure_as_retryable_not_a_failed_verdict(
    hive, fakebd, monkeypatch, capsys
):
    """bh-u9ip: a validate_cmd component (the license gate) that could not reach a network
    dependency exits `RETRYABLE_VALIDATION_EXIT` (75), not the ordinary 1/127 a real
    policy/config failure uses. `submit` must surface that as a distinct, retryable condition —
    never as a validation FAILURE — and must open no gate and mutate no bead state, exactly as
    an ordinary validation failure already does not."""
    fakebd.seed("mr-net", title="t")
    work.claim(bead="mr-net", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-net"), "feat: the change")
    monkeypatch.setattr(worktree, "clean_checkout", lambda *a, **kw: work.RETRYABLE_VALIDATION_EXIT)

    with pytest.raises(typer.Exit) as exc:
        work.submit(bead="mr-net", hive="myrepo")

    assert exc.value.exit_code == work.RETRYABLE_VALIDATION_EXIT
    err = capsys.readouterr().err
    assert "retry" in err.lower() and "not" in err.lower() and "policy" in err.lower()
    assert "review" not in fakebd.states.get("mr-net", {})  # no state change
    assert not fakebd.did("set-state", "mr-net")
    assert not fakebd.did("gate", "create")


def test_vres_labels_retryable_distinctly_from_a_failed_verdict():
    """bh-u9ip: the otel attribute must not fold a network-unreachable exit into `fail` — the
    whole point is that a network blip and a real failed verdict read differently downstream."""
    assert work._vres(0) == "pass"
    assert work._vres(1) == "fail"
    assert work._vres(work.RETRYABLE_VALIDATION_EXIT) == "retryable"


def test_submit_clean_local_gate_no_push(hive, fakebd):
    fakebd.seed("mr-4", title="t")
    work.claim(bead="mr-4", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-4"), "feat: the change")
    work.submit(bead="mr-4", hive="myrepo")
    assert fakebd.states["mr-4"]["review"] == "pending"
    assert fakebd.did("gate", "create", "--blocks", "mr-4")
    assert not _remote_has(hive, "wt/bead/issue/mr-4")  # local gate → no push
    assert fakebd.did("dolt", "push")  # bh-dw3e.6: submit pushes bead STATE regardless of gate


def test_submit_with_the_single_pusher_requests_a_flush_and_never_pushes(hive, fakebd):
    """bh-kptl2v: with ``hive.sync.single_pusher`` on, submit commits the bead state locally,
    marks the store unpushed and requests an IMMEDIATE flush from the host daemon's pusher; it
    never runs ``bd dolt push`` itself."""
    from beadhive import hive_sync_state, state_unpublished

    text = hive.cfg_path.read_text().replace(
        "prefix: mr, kind: personal}",
        "prefix: mr, kind: personal, hive: {sync: {single_pusher: true}}}",
    )
    hive.cfg_path.write_text(text)
    config_store.clear_load_cache()
    fakebd.seed("mr-4", title="t")
    work.claim(bead="mr-4", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-4"), "feat: the change")
    work.submit(bead="mr-4", hive="myrepo")
    assert fakebd.states["mr-4"]["review"] == "pending"
    assert not fakebd.did("dolt", "push")
    assert fakebd.did("dolt", "commit")
    assert hive_sync_state.recorded("mr").flush_requested_at is not None
    assert len(state_unpublished.read_pending()) == 1


def test_submit_reaps_only_the_exact_branch_refine_backups(hive, fakebd):
    fakebd.seed("mr-safety", title="t")
    work.claim(bead="mr-safety", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-safety"), "feat: the change")
    branch = "wt/bead/issue/mr-safety"
    owned = f"{branch}.refine-20260902T031122Z"
    foreign = f"{branch}.refine-latest"
    _git("branch", owned, cwd=hive.main)
    _git("branch", foreign, cwd=hive.main)

    work.submit(bead="mr-safety", hive="myrepo")

    assert not _git("branch", "--list", owned, cwd=hive.main).stdout.strip()
    assert _git("branch", "--list", foreign, cwd=hive.main).stdout.strip()


def test_submit_remote_push_warning_still_reaps_locally_accepted_refine_backup(
    hive, fakebd, capsys
):
    fakebd.seed("mr-safety-push", title="t")
    work.claim(bead="mr-safety-push", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-safety-push"), "feat: the change")
    branch = "wt/bead/issue/mr-safety-push"
    backup = f"{branch}.refine-20260902T031122Z"
    _git("branch", backup, cwd=hive.main)
    fakebd.dolt_push_rc = 1
    fakebd.dolt_push_err = "Error: push to origin: connection refused"

    work.submit(bead="mr-safety-push", hive="myrepo")

    assert fakebd.states["mr-safety-push"]["review"] == "pending"
    assert not _git("branch", "--list", backup, cwd=hive.main).stdout.strip()
    assert "state push failed" in capsys.readouterr().err


def test_submit_local_gate_failure_retains_refine_backup(hive, fakebd, monkeypatch):
    fakebd.seed("mr-safety-gate", title="t")
    work.claim(bead="mr-safety-gate", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-safety-gate"), "feat: the change")
    branch = "wt/bead/issue/mr-safety-gate"
    backup = f"{branch}.refine-20260902T031122Z"
    _git("branch", backup, cwd=hive.main)

    def fail_gate(*_args, **_kwargs):
        raise typer.Exit(1)

    monkeypatch.setattr(work, "_open_submit_gate", fail_gate)
    with pytest.raises(typer.Exit):
        work.submit(bead="mr-safety-gate", hive="myrepo")

    assert _git("branch", "--list", backup, cwd=hive.main).stdout.strip()


def test_submit_ghpr_gate_pushes(hive, fakebd, fakegh, monkeypatch):
    monkeypatch.setattr(config, "review_gate", lambda cfg, entry: "gh:pr")
    fakebd.seed("mr-5", title="t")
    work.claim(bead="mr-5", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-5"), "feat: x")
    work.submit(bead="mr-5", hive="myrepo")
    assert _remote_has(hive, "wt/bead/issue/mr-5")  # out-of-process gate → branch pushed
    assert fakebd.states["mr-5"]["review"] == "pending"


def test_submit_epic_accepts_gate_despite_dep_refusal(hive, fakebd):
    """bd creates the gate bead first, then refuses the blocking dep onto an epic ("epics can
    only block other epics", beads 1.1.0). A molecule submit must accept that dep-less gate —
    the review lifecycle matches gates by description, and an in_progress epic is never in
    bd ready — instead of aborting with an orphaned open gate."""
    _start_and_land_children(hive, fakebd, "mr-90", count=1, dispatcher="disp/alice")
    work.submit(bead="mr-90", as_="disp/alice", hive="myrepo")
    assert fakebd.states["mr-90"]["review"] == "pending"
    assert any(g["status"] == "open" and "mr-90" in g["description"] for g in fakebd.gates)


# ---- claim authority seam: submit defaults to the recorded claim holder (bh-ejlq) ----


def test_submit_without_as_defaults_to_recorded_claim_holder(hive, fakebd, monkeypatch):
    """The root-cause regression: claim (explicit `--as`) records the seat via the ClaimAuthority
    seam; a later submit with NO `--as` and no env identity to fall back on must resolve the SAME
    actor from that record — not fail with 'no longer holds the claim' — because it was never
    re-derived independently in the first place."""
    hive.cfg_path.write_text(CONFIG_YAML_NO_STATIC_NAME)  # no static identity.name to fall back on
    monkeypatch.delenv("BH_DEV", raising=False)
    monkeypatch.delenv("WS_DEV", raising=False)
    monkeypatch.delenv("WS_CREW", raising=False)
    fakebd.seed("mr-210", title="t")

    work.claim(bead="mr-210", as_="dev/custom", hive="myrepo")
    assert fakebd.beads["mr-210"]["assignee"] == "dev/custom"
    _commit(_wt(hive, "mr-210"), "feat: the change")
    work.submit(bead="mr-210", as_="", hive="myrepo")  # no --as this time — must not raise

    assert fakebd.states["mr-210"]["review"] == "pending"
    assert fakebd.did("gate", "create", "--blocks", "mr-210")
    # the bead is still assigned to the recorded holder — submit never re-claimed/reassigned it
    # under a different, independently re-derived identity
    assert fakebd.beads["mr-210"]["assignee"] == "dev/custom"
    # the state-push (bd dolt commit) ran AS the recorded holder, not some other re-derived actor
    assert any(
        actor == "dev/custom" and args[:2] == ["dolt", "commit"] for actor, args in fakebd.calls
    )


def test_submit_explicit_as_mismatched_holder_still_refused(hive, fakebd):
    """An explicit `--as` that disagrees with who actually holds the claim is still refused — the
    claim-authority default only kicks in when `--as` is omitted."""
    fakebd.seed("mr-211", title="t")
    work.claim(bead="mr-211", as_="dev/custom", hive="myrepo")
    _commit(_wt(hive, "mr-211"), "feat: x")

    with pytest.raises(typer.Exit):
        work.submit(bead="mr-211", as_="dev/mallory", hive="myrepo")

    assert "review" not in fakebd.states.get("mr-211", {})
    assert not fakebd.did("gate", "create", "--blocks", "mr-211")


def test_submit_refuses_never_claimed_bead(hive, fakebd):
    """A bead that was never claimed has no worktree at all — submit refuses outright, independent
    of the claim-authority default-actor path."""
    fakebd.seed("mr-212", title="t")

    with pytest.raises(typer.Exit):
        work.submit(bead="mr-212", hive="myrepo")

    assert "review" not in fakebd.states.get("mr-212", {})
    assert not fakebd.did("gate", "create", "--blocks", "mr-212")


# ---- idempotent submit: reuse the same-sha gate, supersede stale ones (bh-c3il) ----


def test_resubmit_same_sha_reuses_open_gate(hive, fakebd):
    """Submitting twice at the same sha is idempotent: the open review gate is REUSED — no
    duplicate gate is created, so approve/merge can never disagree about which gate counts."""
    fakebd.seed("mr-160", title="t")
    work.claim(bead="mr-160", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-160"), "feat: the change")
    work.submit(bead="mr-160", hive="myrepo")
    work.submit(bead="mr-160", hive="myrepo")  # same sha — reuse, not a second gate
    review = [g for g in fakebd.gates if work_logic.is_review_gate_desc(g["description"])]
    assert len(review) == 1 and review[0]["status"] == "open"
    assert fakebd.states["mr-160"]["review"] == "pending"


def test_resubmit_supersedes_stale_gates_and_self_heals_duplicates(hive, fakebd):
    """A resubmit at a NEW sha resolves every open review gate for the old sha ('superseded by
    resubmit <sha>') — including duplicates left behind by pre-bh-c3il submits — then opens
    exactly one fresh gate, so the whole flow converges without manual `bd gate resolve`."""
    fakebd.seed("mr-161", title="t")
    work.claim(bead="mr-161", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-161"), "feat: v1")
    work.submit(bead="mr-161", hive="myrepo")
    # a duplicate open review gate left behind by an older (non-idempotent) submit
    fakebd.gates.append(
        {
            "id": "dup0",
            "status": "open",
            "description": "blocks mr-161\n\nReason: review 0ddba11",
            "await_type": "human",
        }
    )
    _commit(_wt(hive, "mr-161"), "fix: v2")  # new sha → both open gates are now stale
    work.submit(bead="mr-161", hive="myrepo")

    sha = _git("rev-parse", "--short", "HEAD", cwd=_wt(hive, "mr-161")).stdout.strip()
    open_review = [
        g
        for g in fakebd.gates
        if g["status"] == "open" and work_logic.is_review_gate_desc(g["description"])
    ]
    assert len(open_review) == 1 and sha in open_review[0]["description"]
    assert fakebd.did("gate", "resolve", "dup0", f"superseded by resubmit {sha}")
    # …and the flow converges: ONE approve + merge, no manual gate surgery needed
    fakebd.resolve_review("mr-161")
    work.merge(bead="mr-161", hive="myrepo", rm=False, molecule=False)
    assert fakebd.beads["mr-161"]["status"] == "closed"


# ---- validation verdict ledger at submit + at the landing boundary -----------
#
# Submit is the trusted-local opt-in: a green verdict recorded for the exact (TREE,
# validate_cmd) skips the redundant clean-checkout, so a re-submit of unchanged content is a
# true end-to-end no-op (composes with the bh-c3il gate reuse above).
#
# The LANDING boundaries — merge, its post-merge tip check, finish and batch land — read the
# same ledger since bh-ku9n9.17 (ADR Decision 4, `docs/design/attested-green-adr.md`), on EXACT
# TREE MATCH ONLY. That is not a second rule bolted on: the key has been (tree, cmd_hash) since
# bh-ku9n9.3, so a hit IS the exact-tree test and no landing caller compares trees itself. The
# tests below are the guard on the other side of that: the two that used to assert the blanket
# refusal now assert the hit, and the block after them proves the MISS at the landing boundary
# for every way "the same code" can be less than the same tree — a moved base, the same patch on
# a new base, a subtree, a changed command, an expired entry, a red verdict, and an unresolvable
# rev. Wrong reuse at landing has to stay impossible; that is what these are for.


def _logging_validate(hive, monkeypatch, name="validate-runs.log"):
    """Point validate_cmd (every phase) at a command that logs each execution — the observable
    'did the clean-checkout validation actually run' seam."""
    log = hive.cfg_path.parent / name
    monkeypatch.setattr(
        config,
        "validate_cmd",
        lambda cfg, entry, phase=None, main_gate=False: f"sh -c 'echo ran >> {log}'",
    )
    return log


def _run_count(log):
    return len(log.read_text().splitlines()) if log.exists() else 0


def _wait_validation_state(root, predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        path = root / "state.json"
        try:
            state = json.loads(path.read_text()) if path.exists() else {}
        except (OSError, ValueError):
            state = {}
        if predicate(state):
            return state
        time.sleep(0.02)
    raise AssertionError("validation sentinel did not reach the expected state")


def _submit_in_process(bead, results, fakebd, active_retry=None):
    work.run = fakebd
    bd_mod._run = fakebd
    plan.verify_epic = lambda *a, **k: []
    if active_retry is not None:
        original_running_runs = validation_records.running_runs

        def running_runs(*args, **kwargs):
            runs = original_running_runs(*args, **kwargs)
            if runs:
                active_retry.set()
            return runs

        validation_records.running_runs = running_runs
    output = io.StringIO()
    rc = 0
    try:
        with redirect_stdout(output), redirect_stderr(output):
            work.submit(bead=bead, as_="", hive="myrepo")
    except typer.Exit as exc:
        rc = int(exc.exit_code or 0)
    results.put((bead, rc, output.getvalue()))


@pytest.mark.integration
@pytest.mark.parametrize("slots", [1, 2])
def test_concurrent_submit_processes_share_host_capacity_and_coalesce_retry(
    hive, fakebd, monkeypatch, slots
):
    """The incident shape through the public submit command callback, not just its lock helper:
    two different bead submits plus an exact retry run as OS processes. This covers active-submit
    discovery/diagnostics, phase routing, clean-checkout admission, and terminal coalescing in one
    proof while the existing FakeBd keeps the lifecycle backend deterministic and lightweight.
    """
    state_root = hive.cfg_path.parent / f"submit-sentinel-{slots}"
    sentinel = hive.cfg_path.parent / "submit_sentinel.py"
    sentinel.write_text(
        """\
import atexit, fcntl, json, os, signal, sys, time
from pathlib import Path

root = Path(sys.argv[1])
root.mkdir(parents=True, exist_ok=True)
identity = Path('identity.txt').read_text().strip()
lock_path = root / 'state.lock'
state_path = root / 'state.json'
left = False

def change(delta):
    with lock_path.open('a+') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            state = json.loads(state_path.read_text()) if state_path.exists() else {
                'active': 0, 'peak': 0, 'children': {}}
            state['active'] += delta
            if delta > 0:
                state['peak'] = max(state['peak'], state['active'])
                state['children'][identity] = state['children'].get(identity, 0) + 1
            state_path.write_text(json.dumps(state, sort_keys=True))
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

def leave(*_args):
    global left
    if not left:
        left = True
        change(-1)
    if _args:
        raise SystemExit(128 + signal.SIGTERM)

change(1)
atexit.register(leave)
signal.signal(signal.SIGTERM, leave)
while not (root / 'release').exists():
    time.sleep(0.02)
"""
    )
    command = f"{sys.executable} {sentinel} {state_root}"
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            f'validate_cmd: "{command}"\n  validation_slots: {slots}',
        )
    )
    monkeypatch.setenv("BH_VALIDATION_SLOT_ROOT", str(hive.cfg_path.parent / "host-slots"))
    for bead, identity_value in (("mr-submit-a", "A"), ("mr-submit-b", "B")):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        target = _wt(hive, bead)
        (target / "identity.txt").write_text(f"{identity_value}\n")
        _git("add", "identity.txt", cwd=target)
        _git("commit", "-qm", f"feat: submit identity {identity_value}", cwd=target)

    ctx = process_context()
    results = ctx.Queue()
    active_retry = ctx.Event()
    leader = ctx.Process(target=_submit_in_process, args=("mr-submit-a", results, fakebd))
    leader.start()
    _wait_validation_state(state_root, lambda state: state.get("children", {}).get("A") == 1)
    other = ctx.Process(target=_submit_in_process, args=("mr-submit-b", results, fakebd))
    duplicate = ctx.Process(
        target=_submit_in_process,
        args=("mr-submit-a", results, fakebd, active_retry),
    )
    duplicate.start()
    assert active_retry.wait(10), "exact retry did not observe the active submit blocker"
    other.start()
    if slots == 2:
        _wait_validation_state(state_root, lambda state: state.get("peak") == 2)
    else:
        assert _wait_validation_state(state_root, lambda state: "peak" in state).get("peak") == 1
    (state_root / "release").touch()

    # Drain the queue before joining. Each child includes its captured CLI transcript; under the
    # full xdist gate that can exceed a multiprocessing pipe buffer, whose feeder then keeps the
    # otherwise-finished process alive until the parent consumes it.
    outcomes = [results.get(timeout=30) for _ in range(3)]
    for process in (leader, other, duplicate):
        process.join(30)
        assert process.exitcode == 0
    assert sorted((bead, rc) for bead, rc, _output in outcomes) == [
        ("mr-submit-a", 0),
        ("mr-submit-a", 0),
        ("mr-submit-b", 0),
    ]
    state = _wait_validation_state(state_root, lambda value: value.get("active") == 0)
    assert state["peak"] == slots
    assert state["children"] == {"A": 1, "B": 1}
    duplicate_output = "\n".join(output for bead, _rc, output in outcomes if bead == "mr-submit-a")
    assert "validation already active" in duplicate_output
    assert "coalesced with blocker run" in duplicate_output

    root = hive.main / ".git" / "bh" / "validation"
    uses = [json.loads(path.read_text()) for path in (root / "uses").glob("*.json")]
    assert sum(use.get("coalesced") is True for use in uses) == 1
    assert not list((root / "active").glob("*.json"))
    assert not list((_wt(hive, "verify-placeholder").parent).glob("verify-*"))


def test_resubmit_same_sha_reuses_validation_verdict(hive, fakebd, monkeypatch, capsys):
    """Submitting twice at the same sha runs the clean-checkout validation ONCE: the second
    submit reuses the recorded green verdict (and prints so) instead of re-burning a full run."""
    log = _logging_validate(hive, monkeypatch)
    fakebd.seed("mr-170", title="t")
    work.claim(bead="mr-170", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-170"), "feat: the change")

    work.submit(bead="mr-170", hive="myrepo")
    assert _run_count(log) == 1
    work.submit(bead="mr-170", hive="myrepo")  # same sha — verdict reused, no second run
    assert _run_count(log) == 1
    assert "validation verdict reused" in capsys.readouterr().out
    assert fakebd.states["mr-170"]["review"] == "pending"


def test_resubmit_new_sha_revalidates(hive, fakebd, monkeypatch):
    """A new commit changes the sha half of the key — the second submit validates fresh."""
    log = _logging_validate(hive, monkeypatch)
    fakebd.seed("mr-171", title="t")
    work.claim(bead="mr-171", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-171"), "feat: v1")
    work.submit(bead="mr-171", hive="myrepo")
    _commit(_wt(hive, "mr-171"), "fix: v2")
    work.submit(bead="mr-171", hive="myrepo")
    assert _run_count(log) == 2


def _spy_lookups(monkeypatch):
    """Record every ledger lookup as (rev, hit) — the seam for "did the landing boundary consult
    the ledger, and did it hit". Returns the list, which fills as the verbs run."""
    seen = []
    real = validation_ledger.green_verdict

    def spy(entry, rev, cmd, ttl=None, cfg=None):
        hit = real(entry, rev, cmd, ttl, cfg)
        seen.append((rev, hit))
        return hit

    monkeypatch.setattr(validation_ledger, "green_verdict", spy)
    return seen


def _tree(ref, cwd):
    """The TREE hash `ref` names — the ledger's identity half, resolved independently here so a
    test can say which tree a lookup was actually about."""
    return _git("rev-parse", f"{ref}^{{tree}}", cwd=cwd).stdout.strip()


def test_merge_consults_the_ledger_at_the_landing_boundary(hive, fakebd, monkeypatch):
    """(rewrite of test_merge_never_consults_verdict_ledger — bh-dfx0's blanket refusal, relaxed
    by ADR Decision 4 and wired by bh-ku9n9.17.)

    The landing boundary DOES consult the ledger now, and this pins the only reason it may hit:
    the post-merge lookup is about a tree byte-identical to the one submit validated, because a
    `--no-ff` merge onto an UNMOVED main adds no content. Submit misses (nothing recorded yet)
    and the landing hits — one lookup each, and the hit's tree is the branch tip's tree."""
    seen = _spy_lookups(monkeypatch)
    fakebd.seed("mr-172", title="t")
    work.claim(bead="mr-172", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-172"), "feat: the change")
    work.submit(bead="mr-172", hive="myrepo")
    assert [hit for _rev, hit in seen] == [None]  # submit looked, found nothing yet
    tip_tree = _tree("HEAD", cwd=_wt(hive, "mr-172"))

    fakebd.approve("mr-172")
    work.merge(bead="mr-172", hive="myrepo", rm=False, molecule=False)

    assert len(seen) == 2  # the landing boundary consults it — one post-merge tip lookup
    landing_rev, landing_hit = seen[1]
    assert landing_hit is not None  # …and hits
    # the hit is an exact tree match by construction: the key IS the match
    assert landing_hit["tree"] == tip_tree == _tree(landing_rev, cwd=hive.main)
    assert _tree("main", cwd=hive.main) == tip_tree  # main moved to a tree already proved
    assert fakebd.beads["mr-172"]["status"] == "closed"


def test_merge_reuses_the_recorded_green_on_an_exact_tree_match(hive, fakebd, monkeypatch, capsys):
    """(rewrite of test_merge_revalidates_despite_recorded_green — same inversion, ADR Decision 4.)

    The payoff the epic exists for: with a green recorded by submit, landing onto an unmoved main
    costs ZERO extra validation runs — the merge commit's tree is the tree that was already
    tested. The run count must not grow, and the operator is told why it didn't."""
    log = _logging_validate(hive, monkeypatch)
    fakebd.seed("mr-173", title="t")
    work.claim(bead="mr-173", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-173"), "feat: the change")
    work.submit(bead="mr-173", hive="myrepo")
    runs_after_submit = _run_count(log)
    assert runs_after_submit == 1

    fakebd.approve("mr-173")
    work.merge(bead="mr-173", hive="myrepo", rm=False, molecule=False)

    assert _run_count(log) == runs_after_submit  # the land rode the tip's verdict
    assert "validation verdict reused" in capsys.readouterr().out
    # and it really landed — the saving is on a completed merge, not a skipped one
    assert fakebd.beads["mr-173"]["status"] == "closed"
    assert _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip().startswith("chore(merge)")


# ---- landing-boundary MISSES: every way "the same code" is not the same tree ----
#
# The value of the two tests above, in their previous form, was that they made landing-time reuse
# impossible. These make WRONG landing-time reuse impossible, which is the harder property. Each
# one lands for real and asserts the gate RAN — a miss is always "pay the full cost", never a
# quiet pass.


def _put_verdict(hive, tree, cmd, rc=0, age=0.0):
    """Plant an authoritative execution fact for an adversarial landing lookup."""
    entry = {"provider": "github", "org": "myorg", "repo": "myrepo"}
    root = private_paths.git_private_root(hive.main)
    assert root is not None
    shutil.rmtree(root / "validation", ignore_errors=True)
    validation_ledger.record(entry, tree, cmd, rc)
    if age:
        age_verdict(hive.main, entry, tree, cmd, age)


def _submitted_bead(hive, fakebd, bead, fname="change.txt", body="feat: the change"):
    """claim → commit → submit: the state every landing test starts from (a green verdict for the
    branch tip's tree, recorded by submit). Returns the bead's worktree path."""
    fakebd.seed(bead, title="t")
    work.claim(bead=bead, as_="", hive="myrepo")
    wt = _wt(hive, bead)
    (wt / fname).parent.mkdir(parents=True, exist_ok=True)  # `fname` may name a subdirectory
    _commit(wt, body, fname=fname)
    work.submit(bead=bead, hive="myrepo")
    return wt


def test_landing_misses_when_the_base_moved(hive, fakebd, monkeypatch, capsys):
    """Moved base: main advanced under the branch, so the --no-ff merge tree matches NEITHER
    parent — nothing ever validated that combination and the gate runs. This is the case the
    whole relaxation depends on getting right; a hit here would land untested content."""
    log = _logging_validate(hive, monkeypatch)
    wt = _submitted_bead(hive, fakebd, "mr-180")
    tip_tree = _tree("HEAD", cwd=wt)
    _commit(hive.main, "chore: unrelated main work", fname="other.txt")  # main moves underneath
    capsys.readouterr()

    fakebd.approve("mr-180")
    work.merge(bead="mr-180", hive="myrepo", rm=False, molecule=False)

    assert _tree("main", cwd=hive.main) != tip_tree  # a tree no verdict was ever earned at
    assert _run_count(log) == 2  # …so the landing gate ran for real
    assert "validation verdict reused" not in capsys.readouterr().out
    assert fakebd.beads["mr-180"]["status"] == "closed"


def test_landing_misses_the_same_patch_on_a_new_base(hive, fakebd, monkeypatch, capsys):
    """Same patch, new base (the rebase/cherry-pick row of the ADR's equality matrix): the
    branch's diff is byte-identical before and after the rebase, and that buys it nothing — the
    verdict was earned at the OLD tree, the landing tree is a different one, so it revalidates."""
    log = _logging_validate(hive, monkeypatch)
    wt = _submitted_bead(hive, fakebd, "mr-181")
    patch_before = _git("show", "--format=", "HEAD", cwd=wt).stdout
    old_tree = _tree("HEAD", cwd=wt)

    _commit(hive.main, "chore: unrelated main work", fname="other.txt")
    _git("rebase", "main", cwd=wt)  # same patch, replayed onto a different base
    assert _git("show", "--format=", "HEAD", cwd=wt).stdout == patch_before  # identical patch
    assert _tree("HEAD", cwd=wt) != old_tree  # …different tree
    # The rebased commit is what review sees and approves, with no second submit run (bh-ayaytq).
    rebased = _git("rev-parse", "HEAD", cwd=wt).stdout.strip()
    work_logic.ensure_review_gate(hive.main, "mr-181", rebased, "human")
    capsys.readouterr()

    fakebd.approve("mr-181")
    work.merge(bead="mr-181", hive="myrepo", rm=False, molecule=False)

    assert _run_count(log) == 2  # the identical patch earned no reuse
    assert "validation verdict reused" not in capsys.readouterr().out


def test_landing_misses_a_subtree_match(hive, fakebd, monkeypatch, capsys):
    """Subtree match: a real, resolvable tree object that is PART of the landing tree is not the
    landing tree. The ledger is left holding a green for exactly that subtree and nothing else —
    a lookup that ever accepted "a tree we know about" instead of "this tree" would hit here."""
    log = _logging_validate(hive, monkeypatch)
    wt = _submitted_bead(hive, fakebd, "mr-182", fname="sub/nested.txt")
    subtree = _git("rev-parse", "HEAD:sub", cwd=wt).stdout.strip()
    assert subtree and subtree != _tree("HEAD", cwd=wt)
    _put_verdict(hive, subtree, config.validate_cmd(None, None))  # the ONLY verdict on record
    capsys.readouterr()

    fakebd.approve("mr-182")
    work.merge(bead="mr-182", hive="myrepo", rm=False, molecule=False)

    assert _run_count(log) == 2  # the containing tree was never proved — the gate ran
    assert "validation verdict reused" not in capsys.readouterr().out


def test_landing_misses_when_the_validate_command_changed(hive, fakebd, monkeypatch, capsys):
    """Changed command: the tree is identical and the verdict still does not transfer, because
    cmd_hash is the other half of the key. A verdict earned under a weaker (or just different)
    gate can never be honored by the one actually being run."""
    logs = {}

    def per_phase(cfg, entry, phase=None, main_gate=False):
        log = logs.setdefault(phase, hive.cfg_path.parent / f"{phase}.log")
        return f"sh -c 'echo ran >> {log}'"  # same shape, different string per phase

    monkeypatch.setattr(config, "validate_cmd", per_phase)
    wt = _submitted_bead(hive, fakebd, "mr-183")
    tip_tree = _tree("HEAD", cwd=wt)
    capsys.readouterr()

    fakebd.approve("mr-183")
    work.merge(bead="mr-183", hive="myrepo", rm=False, molecule=False)

    assert _tree("main", cwd=hive.main) == tip_tree  # identical content…
    assert _run_count(logs["merge"]) == 1  # …but the merge phase's own command ran
    assert "validation verdict reused" not in capsys.readouterr().out


def test_landing_misses_an_entry_past_the_configured_ledger_ttl(hive, fakebd, monkeypatch, capsys):
    """Expired: the entry is aged past this hive's CONFIGURED work.ledger_ttl (PT30M here) while
    still being well inside the P1D default — so what expires it is the operator's setting, not a
    hardcoded constant. An old green is weaker evidence and is not served."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace('validate_cmd: "true"', 'validate_cmd: "true"\n  ledger_ttl: PT30M')
    )
    log = _logging_validate(hive, monkeypatch)
    wt = _submitted_bead(hive, fakebd, "mr-184")
    _put_verdict(hive, _tree("HEAD", cwd=wt), config.validate_cmd(None, None), age=31 * 60)
    capsys.readouterr()

    fakebd.approve("mr-184")
    work.merge(bead="mr-184", hive="myrepo", rm=False, molecule=False)

    assert _run_count(log) == 2  # 31 minutes old under a 30-minute TTL → stale → gate runs
    assert "validation verdict reused" not in capsys.readouterr().out


def test_landing_misses_a_recorded_red_verdict(hive, fakebd, monkeypatch, capsys):
    """Red: a recorded FAILURE for the exact landing tree is never reused. rc is the sole verdict
    (bh-ku9n9.20) and only rc == 0 is a hit, so a red tree is re-proved, never served."""
    log = _logging_validate(hive, monkeypatch)
    wt = _submitted_bead(hive, fakebd, "mr-185")
    _put_verdict(hive, _tree("HEAD", cwd=wt), config.validate_cmd(None, None), rc=1)
    capsys.readouterr()

    fakebd.approve("mr-185")
    work.merge(bead="mr-185", hive="myrepo", rm=False, molecule=False)

    assert _run_count(log) == 2  # the red entry bought nothing
    assert "validation verdict reused" not in capsys.readouterr().out


def test_landing_misses_when_the_rev_cannot_be_resolved(hive, fakebd, monkeypatch, capsys):
    """Fail-safe (bh-ku9n9.3): a rev git cannot resolve is used VERBATIM, so a resolve/no-resolve
    mismatch between the writer and the landing reader can only miss. The landing boundary must
    never turn a lookup failure into a hit — here rev-parse fails only for the reader, and the
    gate runs exactly as it would have before any of this existed."""
    log = _logging_validate(hive, monkeypatch)
    _submitted_bead(hive, fakebd, "mr-186")  # recorded under the RESOLVED tree
    monkeypatch.setattr(  # …now the ledger can no longer resolve anything
        validation_ledger, "run", lambda *a, **k: _CP(1, "", "fatal: not a git repository")
    )
    capsys.readouterr()

    fakebd.approve("mr-186")
    work.merge(bead="mr-186", hive="myrepo", rm=False, molecule=False)

    assert _run_count(log) == 2  # unresolvable → miss → revalidate, never a hit
    assert "validation verdict reused" not in capsys.readouterr().out
    assert fakebd.beads["mr-186"]["status"] == "closed"


# ---- the other two landing boundaries: finish (+ postland) and batch land -------
# (helpers `_land_two_bead_molecule` / `_submit_and_approve_batch` live with their own suites
# further down — the flows are theirs; what's asserted here is the ledger contract.)


def test_finish_and_postland_reuse_the_molecule_verdict(hive, fakebd, monkeypatch, capsys):
    """The molecule land under `conservative` — its two validations are the assembled-molecule
    pre-land check and the post-land tip re-test — costs ZERO runs when nothing moved: the last
    bead to land onto mol/<epic> already proved that tree, and landing it onto an unmoved main
    reproduces it byte for byte. Both boundaries hit, and the epic still lands."""
    log = _logging_validate(hive, monkeypatch)
    monkeypatch.setattr(config, "validation_mode", lambda cfg, entry: "conservative")
    _land_two_bead_molecule(hive, fakebd, "mr-1")  # setup pays its own validations
    runs_before_land = _run_count(log)
    capsys.readouterr()

    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    assert _run_count(log) == runs_before_land  # molecule + postland: both reused
    assert capsys.readouterr().out.count("validation verdict reused") == 2
    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-1"
    )


def test_batch_land_reuses_the_submitted_verdict(hive, fakebd, monkeypatch, capsys):
    """Batch land validates the batch BRANCH — unchanged since `submit --group` validated it — so
    the same tree under the same command reuses, and the batch lands with no second run."""
    log = _logging_validate(hive, monkeypatch)
    _submit_and_approve_batch(hive, fakebd)
    runs_after_submit = _run_count(log)
    assert runs_after_submit == 1
    capsys.readouterr()

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert _run_count(log) == runs_after_submit
    assert "validation verdict reused" in capsys.readouterr().out
    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.beads["mr-1.2"]["status"] == "closed"


def test_batch_submit_and_merge_run_selected_keys_then_reuse_exact_tree(
    hive, fakebd, tmp_path, capsys
):
    """Group submit records per-key proof, and unchanged group merge reuses each active key.

    Disabled keys stay visible as policy but neither execute nor gain proof.
    """
    log = tmp_path / "group-attest.log"
    _enable_test_attest_catalog(hive, log)
    fakebd.seed("mr-1", title="epic", issue_type="epic")
    _claim_and_commit_batch(hive, fakebd)

    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert log.read_text().splitlines() == ["alpha", "beta"]
    submit_out = capsys.readouterr().out
    assert "alpha: ran green" in submit_out
    assert "beta: ran green" in submit_out
    assert "paused: DISABLED" in submit_out

    fakebd.resolve_review("mr-1.1")
    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert log.read_text().splitlines() == ["alpha", "beta"]
    merge_out = capsys.readouterr().out
    assert merge_out.count("exact-tree verdict reused") == 2
    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.beads["mr-1.2"]["status"] == "closed"

    work.finish(epic="mr-1", hive="myrepo")
    assert log.read_text().splitlines() == ["alpha", "beta"]
    assert "exact-tree verdict reused" in capsys.readouterr().out


def test_batch_merge_refuses_proof_when_sibling_advanced_container_base(
    hive, fakebd, tmp_path, capsys
):
    """A submitted batch head proves only the tree it contains. If a sibling advances the epic
    container afterward, merging would compose both trees without proof of that composition, so
    merge must require a rebase and resubmit before consulting the reusable key verdicts."""
    log = tmp_path / "group-attest.log"
    _enable_test_attest_catalog(hive, log)
    fakebd.seed("mr-1", title="epic", issue_type="epic")
    _submit_and_approve_batch(hive, fakebd)
    assert log.read_text().splitlines() == ["alpha", "beta"]

    container = "wt/bead/epic/mr-1"
    batch = "wt/batch/samefile"
    batch_head = _git("rev-parse", batch, cwd=hive.main).stdout.strip()
    _git("checkout", "-q", container, cwd=hive.main)
    _commit(hive.main, "feat(sibling): advance container", fname="sibling.txt")
    _git("checkout", "-q", "main", cwd=hive.main)
    container_head = _git("rev-parse", container, cwd=hive.main).stdout.strip()
    assert _git("merge-base", container_head, batch_head, cwd=hive.main).stdout.strip() != (
        container_head
    )
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    err = capsys.readouterr().err
    assert "not an ancestor" in err
    assert "unvalidated composition" in err
    assert "Rebase" in err and "resubmit" in err
    assert log.read_text().splitlines() == ["alpha", "beta"]  # no stale proof was consulted
    assert _git("rev-parse", container, cwd=hive.main).stdout.strip() == container_head
    assert fakebd.beads["mr-1.1"]["status"] != "closed"


def test_batch_submit_refuses_when_sibling_advanced_container_base(hive, fakebd, tmp_path, capsys):
    """Do not open review or record proof for a stale batch head that omits the current base."""
    log = tmp_path / "group-attest.log"
    _enable_test_attest_catalog(hive, log)
    _claim_and_commit_batch(hive, fakebd)

    container = "wt/bead/epic/mr-1"
    _git("checkout", "-q", container, cwd=hive.main)
    _commit(hive.main, "feat(sibling): advance before submit", fname="sibling.txt")
    _git("checkout", "-q", "main", cwd=hive.main)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    err = capsys.readouterr().err
    assert "refusing to submit an unvalidated composition" in err
    assert "Rebase" in err and "resubmit" in err
    assert not log.exists()
    assert not [g for g in fakebd.gates if work_logic.is_review_gate_desc(g["description"])]


def test_batch_rebase_requires_resubmit_and_approval_for_rewritten_head(hive, fakebd, capsys):
    """Approval of A cannot authorize B after a required rebase onto a sibling-advanced base."""
    target = _submit_and_approve_batch(hive, fakebd)
    branch = "wt/batch/samefile"
    container = "wt/bead/epic/mr-1"
    approved_a = _git("rev-parse", branch, cwd=hive.main).stdout.strip()

    _git("checkout", "-q", container, cwd=hive.main)
    _commit(hive.main, "feat(sibling): advance container", fname="sibling.txt")
    _git("checkout", "-q", "main", cwd=hive.main)
    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    assert "not an ancestor" in capsys.readouterr().err

    _git("rebase", container, cwd=target)
    rewritten_b = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    assert rewritten_b != approved_a
    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    err = capsys.readouterr().err
    assert f"no resolved review gate for current head {rewritten_b}" in err
    assert fakebd.beads["mr-1.1"]["status"] != "closed"

    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    open_review, resolved_review = work_logic.review_gates("mr-1.1", hive.main)
    assert any(work_logic.review_gate_sha(g["description"]) == rewritten_b for g in open_review)
    assert any(work_logic.review_gate_sha(g["description"]) == approved_a for g in resolved_review)
    fakebd.resolve_review("mr-1.2")  # the shared gate remains approvable through either member

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.beads["mr-1.2"]["status"] == "closed"
    assert _git("cat-file", "-e", f"{container}:sibling.txt", cwd=hive.main).returncode == 0
    assert _git("cat-file", "-e", f"{container}:a.txt", cwd=hive.main).returncode == 0


@pytest.mark.parametrize(
    "reason",
    [
        "review {short}",
        "bh:review {short} batch samefile: mr-1.1, mr-1.2",
    ],
)
def test_batch_merge_accepts_approved_legacy_short_review_marker(hive, fakebd, reason):
    """Both legacy short marker shapes resolve to the exact approved batch head."""
    _submit_and_approve_batch(hive, fakebd)
    head = _git("rev-parse", "wt/batch/samefile", cwd=hive.main).stdout.strip()
    review = [g for g in fakebd.gates if work_logic.is_review_gate_desc(g["description"])]
    assert len(review) == 1
    review[0]["description"] = f"blocks mr-1.1\n\nReason: {reason.format(short=head[:7])}"

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.beads["mr-1.2"]["status"] == "closed"


def test_batch_merge_refuses_unresolvable_legacy_review_marker(hive, fakebd, capsys):
    """A short marker that Git cannot resolve is never treated as approval of the pinned head."""
    _submit_and_approve_batch(hive, fakebd)
    review = [g for g in fakebd.gates if work_logic.is_review_gate_desc(g["description"])]
    review[0]["description"] = "blocks mr-1.1\n\nReason: bh:review 0000000 batch samefile"

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert "no resolved review gate for current head" in capsys.readouterr().err
    assert fakebd.beads["mr-1.1"]["status"] != "closed"


@pytest.mark.parametrize(
    ("close_reason", "refusal"),
    [
        ("changes requested by review/test", "latest review result is a rejection"),
        ("superseded by resubmit deadbee", "no resolved review gate for current head"),
    ],
)
def test_batch_merge_refuses_resolved_nonapproval_for_current_head(
    hive, fakebd, capsys, close_reason, refusal
):
    """Resolution is not authorization when the gate was bounced or administratively superseded."""
    _submit_and_approve_batch(hive, fakebd)
    review = [g for g in fakebd.gates if work_logic.is_review_gate_desc(g["description"])]
    review[0]["close_reason"] = close_reason

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert refusal in capsys.readouterr().err
    assert fakebd.beads["mr-1.1"]["status"] != "closed"


def test_batch_bounce_resume_direct_merge_stays_refused(hive, fakebd, capsys):
    """A bounced gate remains non-authorizing after the developer resumes the shared checkout."""
    _claim_and_commit_batch(hive, fakebd)
    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    fakebd.bounce("mr-1.1")

    work.resume(bead="mr-1.1", as_="", hive="myrepo")
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert "changes-requested" in capsys.readouterr().err
    assert fakebd.beads["mr-1.1"]["status"] != "closed"


def test_batch_submit_carries_unaffected_key_and_records_direct_ledger_states(
    hive, fakebd, tmp_path, monkeypatch
):
    """A real selective receipt runs the affected key and carries only qualified base proof."""
    log = tmp_path / "group-attest.log"
    _enable_test_attest_catalog(hive, log)
    target = _claim_and_commit_batch(hive, fakebd)
    cfg = config.load()
    entry, main, _target, branch = worktree.locate(cfg, "myrepo", branch="batch/samefile")
    base = worktree.integration_base(entry, "mr-1.1", config.integration_branch(cfg, entry))
    base_sha = worktree._ref_sha(main, base)
    keys = selective_validation.attest_keys(selective_validation.config.attest_config(cfg, entry))
    by_name = {key.name: key for key in keys}
    validation_ledger.record(entry, base_sha, by_name["beta"].cmd, 0, cfg=cfg, phase="check")
    resolver = _OneAffectedGroupResolver(entry)
    monkeypatch.setattr(selective_validation, "impact_resolver", lambda *_a, **_k: resolver)

    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert log.read_text().splitlines() == ["alpha"]
    head_sha = worktree.head_full_sha(target)
    assert resolver.calls == [(str(target), base_sha, head_sha, ("alpha", "beta"))]
    assert (
        validation_ledger.key_verdict(entry, head_sha, by_name["alpha"], cfg=cfg).state
        == validation_ledger.KeyVerdictState.CURRENT
    )
    assert (
        validation_ledger.key_verdict(entry, head_sha, by_name["beta"], cfg=cfg).state
        == validation_ledger.KeyVerdictState.CARRIED
    )
    paused = validation_ledger.key_verdict(entry, head_sha, by_name["paused"], cfg=cfg)
    assert paused.state == validation_ledger.KeyVerdictState.ABSENT
    assert paused.reason == "disabled"


def test_batch_submit_refuses_if_pinned_branch_moves_during_selection(
    hive, fakebd, tmp_path, monkeypatch, capsys
):
    """Validation may finish, but a moved batch ref cannot open a review gate for stale proof."""
    _enable_test_attest_catalog(hive, tmp_path / "group-attest.log")
    target = _claim_and_commit_batch(hive, fakebd)
    pinned = worktree.head_full_sha(target)
    seen = {}

    def move_branch(_entry, _cfg, **kwargs):
        seen.update(kwargs)
        _commit(target, "fix: move while validation runs", fname="moved.txt")
        return 0

    monkeypatch.setattr(work_group.selective_validation, "run", move_branch)

    with pytest.raises(typer.Exit):
        work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert seen["head_rev"] == pinned
    assert len(seen["base_rev"]) == 40
    assert seen["repo_path"] == str(target)
    assert "moved during batch validation" in capsys.readouterr().err
    assert "review" not in fakebd.states.get("mr-1.1", {})


def test_batch_key_command_change_invalidates_only_changed_proof(hive, fakebd, tmp_path, capsys):
    """Proof identity includes the opaque command even when the batch tree is unchanged."""
    log = tmp_path / "group-attest.log"
    _enable_test_attest_catalog(hive, log)
    _claim_and_commit_batch(hive, fakebd)
    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    capsys.readouterr()
    hive.cfg_path.write_text(hive.cfg_path.read_text().replace("echo alpha >>", "echo alpha-v2 >>"))
    config_store.clear_load_cache()
    fakebd.resolve_review("mr-1.1")

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert log.read_text().splitlines() == ["alpha", "beta", "alpha-v2"]
    out = capsys.readouterr().out
    assert "alpha: ran green" in out
    assert "beta: exact-tree verdict reused" in out


def test_batch_merge_refuses_if_pinned_branch_moves_after_validation(
    hive, fakebd, tmp_path, monkeypatch, capsys
):
    """Merge validates and merges one immutable SHA, refusing branch movement between them."""
    _enable_test_attest_catalog(hive, tmp_path / "group-attest.log")
    target = _claim_and_commit_batch(hive, fakebd)
    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    fakebd.resolve_review("mr-1.1")
    pinned = worktree.head_full_sha(target)
    seen = {}

    def move_branch(_entry, _cfg, **kwargs):
        seen.update(kwargs)
        _commit(target, "fix: move before merge", fname="moved.txt")
        return 0

    monkeypatch.setattr(work_group.selective_validation, "run", move_branch)

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert seen["head_rev"] == pinned
    assert "moved during batch validation" in capsys.readouterr().err
    assert fakebd.beads["mr-1.1"]["status"] != "closed"


def test_key_ledger_keeps_disabled_unproved_and_unknown_absent_and_red_nonqualifying(
    hive,
):
    """Only qualifying green state can satisfy reuse; policy and failure states fail closed."""
    cfg = config.load()
    entry, _main, _target, _branch = worktree.locate(cfg, "myrepo", bead="mr-ledger")
    rev = worktree._ref_sha(hive.main, "main")
    disabled = AttestKey("disabled", "true", enabled=False, disabled_reason="maintenance")
    unproved = AttestKey("unproved", "true")
    unknown = AttestKey("unknown", "exit 75")
    red = AttestKey("red", "false")
    validation_ledger.record(entry, rev, unknown.cmd, 75, cfg=cfg, phase="submit")
    validation_ledger.record(entry, rev, red.cmd, 1, cfg=cfg, phase="submit")

    assert validation_ledger.key_verdict(entry, rev, disabled, cfg=cfg).state.name == "ABSENT"
    assert validation_ledger.key_verdict(entry, rev, unproved, cfg=cfg).state.name == "ABSENT"
    assert validation_ledger.key_verdict(entry, rev, unknown, cfg=cfg).state.name == "ABSENT"
    red_verdict = validation_ledger.key_verdict(entry, rev, red, cfg=cfg)
    assert red_verdict.state == validation_ledger.KeyVerdictState.CURRENT
    assert not validation_ledger.is_qualifying_green(red_verdict.record)


def test_batch_validation_bypass_does_not_enter_selective_key_runner(
    hive, fakebd, tmp_path, monkeypatch, capsys
):
    """The emergency bypass remains one audited monolithic boundary with a catalog present."""
    log = tmp_path / "group-attest.log"
    _enable_test_attest_catalog(hive, log)
    _enable_validation_bypass(hive)
    _claim_and_commit_batch(hive, fakebd)
    monkeypatch.setattr(
        work_group.selective_validation,
        "run",
        lambda *args, **kwargs: pytest.fail("bypassed group validation selected attest keys"),
    )

    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert not log.exists()
    assert "BYPASSED validation [submit]" in capsys.readouterr().out
    assert fakebd.states["mr-1.1"]["review"] == "pending"
    assert fakebd.states["mr-1.2"]["review"] == "pending"


# ---- check feeds the same verdict ledger submit reuses from (bh-i0p1.4) ----------
#
# `check` is the ordinary pre-submit step — the `work` skill runs it right before `submit` on
# an unchanged sha. Recording ITS verdict too (not just a clean-checkout's) means that ordinary
# two-call sequence pays for validation exactly ONCE: submit's existing reuse path (bh-dfx0)
# fires immediately instead of re-paying the full run `check` just proved green for the same
# commit. Only a run against a CLEAN tree is trustworthy to record — a dirty tree's HEAD sha
# does not represent what `cmd` actually ran against.


def test_check_then_submit_same_sha_runs_validation_once(hive, fakebd, monkeypatch, capsys):
    """A green `check` on a clean tree seeds the ledger; the immediately-following `submit` at
    the same sha reuses it instead of re-validating from a clean checkout."""
    log = _logging_validate(hive, monkeypatch)
    fakebd.seed("mr-180", title="t")
    work.claim(bead="mr-180", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-180"), "feat: the change")

    work.check(bead="mr-180", hive="myrepo")
    assert _run_count(log) == 1
    records = hive.main / ".git/bh/validation"
    assert len(list((records / "runs").glob("*/manifest.json"))) == 1
    assert len(list((records / "uses").glob("*.json"))) == 1

    work.submit(bead="mr-180", hive="myrepo")
    assert _run_count(log) == 1  # submit reused check's verdict — no second run
    assert len(list((records / "runs").glob("*/manifest.json"))) == 1
    assert len(list((records / "uses").glob("*.json"))) == 2
    assert "validation verdict reused" in capsys.readouterr().out
    assert fakebd.states["mr-180"]["review"] == "pending"


@pytest.mark.parametrize("later_verdict", ["red", "none"])
def test_later_nongreen_check_blocks_stale_green_reuse_and_records_fresh_use(
    hive, fakebd, monkeypatch, later_verdict
):
    """A stale 0.15.1 green row cannot override a newer authoritative red/none run."""
    fakebd.seed("mr-180b", title="t")
    work.claim(bead="mr-180b", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-180b"), "feat: the change")
    calls = 0

    original_work_value = config.work_value

    def configured_protocol(cfg, entry, key, default=None):
        if key == "validation_protocol" and later_verdict == "none":
            return "beadhive-validation-result/v1"
        return original_work_value(cfg, entry, key, default)

    monkeypatch.setattr(config, "work_value", configured_protocol)

    def check_result(_cmd, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _CP(0, "", "")
        if later_verdict == "none":
            path = Path(kwargs["env"]["BH_VALIDATION_RESULT_PATH"])
            path.write_text(
                json.dumps(
                    {
                        "protocol": "beadhive-validation-result",
                        "version": 1,
                        "verdict": "none",
                        "reason": "runner refused",
                    }
                )
            )
        return _CP(1, "", "")

    monkeypatch.setattr(work, "run", check_result)
    monkeypatch.setattr(work.converge, "converge", lambda *_args, **_kwargs: None)
    work.check(bead="mr-180b", hive="myrepo")
    with pytest.raises(typer.Exit):
        work.check(bead="mr-180b", hive="myrepo")

    cfg = config.load()
    entry, _main, target, branch = worktree.locate(cfg, "myrepo", "mr-180b")
    executed = []
    original_run = worktree.run

    def observe_fresh(cmd, **kwargs):
        if list(cmd)[:1] != ["git"]:
            executed.append(list(cmd))
        return original_run(cmd, **kwargs)

    monkeypatch.setattr(worktree, "run", observe_fresh)
    assert (
        worktree.clean_checkout(
            entry,
            branch,
            config.validate_cmd(cfg, entry),
            cfg=cfg,
            reuse=True,
            bead="mr-180b",
            phase="submit",
        )
        == 0
    )
    # Priority wrappers may surround the configured command; one observed launch proves the
    # stale green was refused rather than reused, and the tail proves the command stayed intact.
    assert len(executed) == 1
    assert executed[0][-1:] == ["true"]

    root = hive.main / ".git/bh/validation"
    manifests = [json.loads(path.read_text()) for path in (root / "runs").glob("*/manifest.json")]
    assert sorted(item["verdict"] for item in manifests) == ["green", "green", later_verdict]
    uses = [json.loads(path.read_text()) for path in (root / "uses").glob("*.json")]
    assert len(uses) == 3
    assert all(item["reused"] is False for item in uses)
    assert all(item["run_id"] for item in uses)
    assert target.exists()  # provenance target remains the bead worktree for both checks


def test_check_on_dirty_tree_does_not_seed_ledger(hive, fakebd, monkeypatch):
    """A `check` run against a DIRTY tree is never recorded: the uncommitted delta means its
    HEAD sha does not represent what actually ran. The next submit — once that delta is
    committed, at a new sha — still validates fresh rather than trusting a stale/wrong verdict."""
    log = _logging_validate(hive, monkeypatch)
    fakebd.seed("mr-181", title="t")
    work.claim(bead="mr-181", as_="", hive="myrepo")
    wt = _wt(hive, "mr-181")
    (wt / "dirty.txt").write_text("uncommitted\n")  # dirty: never staged/committed

    work.check(bead="mr-181", hive="myrepo")
    assert _run_count(log) == 1
    cfg = config.load()
    entry, _main, _target, _branch = worktree.locate(cfg, "myrepo", "mr-181")
    cmd = config.validate_cmd(cfg, entry)
    assert validation_ledger.green_verdict(entry, worktree.head_full_sha(wt), cmd) is None

    _commit(wt, "feat: the change")  # now clean, at a NEW sha
    work.submit(bead="mr-181", hive="myrepo")
    assert _run_count(log) == 2  # no verdict existed for either sha — validated fresh


def test_record_check_verdict_skips_red_run(hive, fakebd, monkeypatch):
    """A failing check is never recorded. The clean-tree gate is now FIRST (bh-ku9n9.6 files
    triage detail for a red run precisely *because* it is red), so the rc gate has to be proven
    against a GENUINELY CLEAN tree — a tree that fails the clean gate exits before rc is ever
    read, which is why passing a nonexistent path proved nothing: deleting `if rc == 0:`
    outright left that assertion passing. The green call is the control: it shows this tree does
    reach the ledger, so the red call's silence is the rc gate and not the setup."""
    calls = []
    monkeypatch.setattr(validation_ledger, "record", lambda *a, **k: calls.append(a))
    fakebd.seed("mr-183", title="t")
    work.claim(bead="mr-183", as_="", hive="myrepo")
    wt = _wt(hive, "mr-183")
    _commit(wt, "feat: the change")  # clean tree at a real sha
    entry, _main, _target, _branch = worktree.locate(config.load(), "myrepo", "mr-183")

    work._record_check_verdict(entry, wt, "true", 1)
    assert calls == [], "a red run was written to the verdict ledger"

    work._record_check_verdict(entry, wt, "true", 0)
    assert len(calls) == 1, "the clean tree never reached the ledger — the red case proved nothing"

    # Still nothing recorded for a dirty tree, red or green: its HEAD misrepresents what ran.
    (wt / "dirty.txt").write_text("uncommitted\n")
    work._record_check_verdict(entry, wt, "true", 0)
    assert len(calls) == 1


def test_mark_self_check_derives_seat_tree_and_dirty(hive, fakebd, monkeypatch):
    """bh-trgcd.2: the self-check attribution `check` stamps on its verb span — the seat from the
    claim record `claim` already wrote (no `bd` read, and no bead-corpus WRITE), the tree content
    key, and the honest `dirty` flag. Off-path first: with otel off nothing is stamped and none of
    those reads happen at all."""
    seen = []
    monkeypatch.setattr(work.otel, "set_self_check", lambda *a, **k: seen.append((a, k)))
    monkeypatch.setattr(work.otel, "is_active", lambda: False)
    fakebd.seed("mr-184", title="t")
    work.claim(bead="mr-184", as_="dev/ada", hive="myrepo")
    wt = _wt(hive, "mr-184")
    _commit(wt, "feat: the change")
    cfg = config.load()
    entry, _main, _target, _branch = worktree.locate(cfg, "myrepo", "mr-184")

    work._mark_self_check(cfg, entry, wt, 0)
    assert seen == [], "otel off must stamp nothing (and pay for no git/claim reads)"

    monkeypatch.setattr(work.otel, "is_active", lambda: True)
    work._mark_self_check(cfg, entry, wt, 0)
    (args, kw) = seen[-1]
    tree = validation_ledger.tree_of(entry, worktree.head_full_sha(wt))
    assert args == (True,) and kw["seat"] == "dev/ada"
    assert kw["tree"] == tree and kw["dirty"] is False

    # Dirty tree: the SAME tree hash still rides (it's all we honestly have), flagged as not
    # being what ran — otherwise consecutive edits would look like identical content.
    (wt / "dirty.txt").write_text("uncommitted\n")
    work._mark_self_check(cfg, entry, wt, 1)
    (args, kw) = seen[-1]
    assert args == (False,) and kw["tree"] == tree and kw["dirty"] is True


def test_check_exports_a_fresh_empty_test_report_dir(hive, fakebd, monkeypatch):
    """bh-ku9n9.20: `check` exports `BH_TEST_REPORT_DIR` into its validation subprocess too, so
    `check` and `submit` observe a run identically — and hands it a directory that is FRESH and
    EMPTY, with a different path each run. The hostile cases live in
    tests/test_attestation_provider.py; this pins the second of the two exec seams."""
    log = hive.cfg_path.parent / "drops.log"
    d = '"$BH_TEST_REPORT_DIR"'
    probe = f"sh -c 'echo {d} >> {log}; ls -A {d} | wc -l >> {log}'"
    monkeypatch.setattr(
        config, "validate_cmd", lambda cfg, entry, phase=None, main_gate=False: probe
    )
    fakebd.seed("mr-182", title="t")
    work.claim(bead="mr-182", as_="", hive="myrepo")

    work.check(bead="mr-182", hive="myrepo")
    work.check(bead="mr-182", hive="myrepo")

    drop1, count1, drop2, count2 = log.read_text().split()
    assert drop1 and drop2 and drop1 != drop2, "two checks shared one drop zone"
    assert count1 == count2 == "0", "the exported drop zone was not empty at exec"
    for drop in (Path(drop1), Path(drop2)):
        # A check's fresh report directory is now a durable raw artifact rather
        # than a temporary directory. It remains empty here because the probe
        # intentionally writes no report, and its sibling gate log is retained.
        assert drop.is_dir() and not list(drop.iterdir())
        assert (drop.parent / "gate.log").is_file()


def test_check_refuses_relative_artifact_root_before_validation(hive, fakebd, monkeypatch):
    """A hand-edited invalid root must not quietly return to temporary output."""
    fakebd.seed("mr-182-relative", title="t")
    work.claim(bead="mr-182-relative", as_="", hive="myrepo")
    original = config.work_value

    def relative_root(cfg, entry, key, default=None):
        if key == "validation_artifact_root":
            return "relative/artifacts"
        return original(cfg, entry, key, default)

    monkeypatch.setattr(config, "work_value", relative_root)
    with pytest.raises(typer.Exit) as exc:
        work.check(bead="mr-182-relative", hive="myrepo")
    assert exc.value.exit_code == 2
    assert not list((hive.main / ".git/bh/validation/runs").glob("*/manifest.json"))


def test_artifacts_uploaded_command_acknowledges_ci_handoff(hive):
    run = validation_records.begin_run(
        hive.main,
        bead="mr-artifacts",
        phase="check",
        branch="wt/bead/issue/mr-artifacts",
        worktree=hive.main,
        sha="sha",
        tree="tree",
        command_hash="hash",
    )
    validation_records.finish_run(hive.main, run["run_id"], exit_code=1)

    work.artifacts_uploaded(run_id=run["run_id"], hive="myrepo")

    acknowledged = validation_records.read_run(hive.main, run["run_id"])
    assert acknowledged["artifacts_uploaded_at"]


# ---- resume after a bounce: review-gate GC (bh-n5z3.6) -----------------------
#
# The approve/bounce verbs themselves are served by beadhive-core; their policy is covered by
# packages/beadhive-core/tests and the shell composition by tests/test_work_review_shell.py.


def test_resume_gcs_review_gate_orphaned_by_raw_set_state_bounce(hive, fakebd):
    """A raw `bd set-state review=changes-requested` bounce leaves the submit gate OPEN. resume
    GCs it ('orphaned by bounce — cleared on resume') so a same-sha resubmit can't resurrect it."""
    fakebd.seed("mr-203", title="t")
    work.claim(bead="mr-203", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-203"), "feat: x")
    work.submit(bead="mr-203", hive="myrepo")
    # simulate a RAW bounce: state flipped, but the gate is never resolved
    fakebd.states["mr-203"]["review"] = "changes-requested"
    assert any(g["status"] == "open" for g in fakebd.gates)

    work.resume(bead="mr-203", as_="", hive="myrepo")

    assert all(g["status"] == "closed" for g in fakebd.gates)  # orphan gate cleared on resume
    assert fakebd.did("gate", "resolve", "orphaned by bounce — cleared on resume")


# ---- merge -----------------------------------------------------------------


def _take_to_approved(hive, fakebd, bead, msg="feat: the change"):
    """claim → commit → submit → reviewer approves; leaves the bead ready to merge."""
    work.claim(bead=bead, as_="", hive="myrepo")
    _commit(_wt(hive, bead), msg)
    work.submit(bead=bead, hive="myrepo")
    fakebd.approve(bead)


def test_merge_no_ff_lands_and_closes(hive, fakebd):
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")

    work.merge(bead="mr-10", hive="myrepo", rm=False, molecule=False)

    # a real merge commit landed on the integration branch (two parents, --no-ff)
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=hive.main).stdout.strip() == "main"
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == "chore(merge): bead mr-10"
    )
    parents = _git("rev-list", "--parents", "-n", "1", "HEAD", cwd=hive.main).stdout.split()
    assert len(parents) == 3  # commit + two parents
    # merge commit carries the agent-mode merger identity, and the bead's change is integrated
    assert _git("log", "-1", "--format=%an", cwd=hive.main).stdout.strip() == "dev/default"
    assert (hive.main / "change.txt").exists()
    assert fakebd.beads["mr-10"]["status"] == "closed"
    assert fakebd.did("merge-slot", "acquire") and fakebd.did("merge-slot", "release")


def test_merge_closes_as_assignee_without_needing_force(hive, fakebd):
    """bh-r8el: `bd close`'s own assignee-vs-actor guard refuses a close attributed to a
    different identity than the bead's assignee — which is exactly what the merge verb used to
    do (close with no actor at all). It must now close AS THE BEAD'S OWN ASSIGNEE, succeeding on
    the first attempt without ever reaching for --force."""
    fakebd.seed("mr-11", title="t")
    _take_to_approved(hive, fakebd, "mr-11")
    fakebd.close_actor_guard.add("mr-11")  # simulate bd's real assignee-vs-actor refusal

    work.merge(bead="mr-11", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["mr-11"]["status"] == "closed"
    close_calls = [(actor, args) for actor, args in fakebd.calls if args[:2] == ["close", "mr-11"]]
    assert len(close_calls) == 1  # the FIRST attempt succeeded — no --force retry needed
    actor, args = close_calls[0]
    assert actor == fakebd.beads["mr-11"]["assignee"] == "dev/default"
    assert "--force" not in args


def test_merge_reports_failure_and_exits_nonzero_when_close_cannot_succeed(hive, fakebd, capsys):
    """bh-3nuo: when a bead genuinely cannot be closed (even after the --force fallback), the
    merge must say so — never print the false "and closed it" — and exit non-zero so a wrapper
    can react. The merge itself already landed; only the bookkeeping close failed."""
    fakebd.seed("mr-12", title="t")
    _take_to_approved(hive, fakebd, "mr-12")
    fakebd.close_always_fails.add("mr-12")

    with pytest.raises(typer.Exit) as ei:
        work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)

    assert ei.value.exit_code != 0
    combined = "".join(capsys.readouterr())
    assert "and closed it" not in combined  # never claim an outcome that wasn't verified
    assert "FAILED to close" in combined
    # the merge itself still landed on the integration branch — only the close bookkeeping failed
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == "chore(merge): bead mr-12"
    )
    assert fakebd.beads["mr-12"]["status"] != "closed"


# ---- bh-4scqlp: never close past an open `blocks` dependency ----------------------------


def _blocks(blocker, status="open"):
    return {"id": blocker, "dependency_type": "blocks", "status": status}


def _force_closes(fakebd, bead):
    return [a for _actor, a in fakebd.calls if a[:2] == ["close", bead] and "--force" in a]


def test_merge_keeps_bead_open_when_a_blocker_is_open(hive, fakebd, capsys):
    """Row: open blocker x merge -> merged, bead KEPT OPEN, blocker named, no --force, exit 0."""
    fakebd.seed("mr-40", title="t")
    _take_to_approved(hive, fakebd, "mr-40")
    fakebd.beads["mr-40"]["dependencies"] = [_blocks("mr-blk")]

    work.merge(bead="mr-40", hive="myrepo", rm=False, molecule=False)  # exit 0: no raise

    out = "".join(capsys.readouterr())
    assert "mr-blk" in out and "KEPT OPEN" in out
    assert "and closed it" not in out
    assert fakebd.beads["mr-40"]["status"] != "closed"
    assert not _force_closes(fakebd, "mr-40")
    # the code did land
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == "chore(merge): bead mr-40"
    )
    assert any(a[:2] == ["note", "mr-40"] and "mr-blk" in a[2] for _x, a in fakebd.calls)


def test_merge_closes_when_every_blocker_is_closed(hive, fakebd):
    """Row: closed blocker x merge -> closes as today (parent-child edges never count)."""
    fakebd.seed("mr-41", title="t")
    _take_to_approved(hive, fakebd, "mr-41")
    fakebd.beads["mr-41"]["dependencies"] = [
        _blocks("mr-done", status="closed"),
        {"id": "mr-par", "dependency_type": "parent-child", "status": "open"},
    ]

    work.merge(bead="mr-41", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["mr-41"]["status"] == "closed"


def test_merge_into_container_keeps_open_with_open_blocker(hive, fakebd, capsys):
    """Row: open blocker x merge into the molecule container -> kept open, blocker named."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1", title="epic")
    cases = (("mr-1.1", [_blocks("mr-blk")]), ("mr-1.2", [_blocks("mr-ok", "closed")]))
    for bid, blockers in cases:
        fakebd.seed(bid, title="t", parent="mr-1", dependencies=blockers)
        work.claim(bead=bid, as_="", hive="myrepo")
        _commit(_wt_of(hive, bid), f"feat: {bid}")
        work.submit(bead=bid, hive="myrepo")
        fakebd.approve(bid)
        work.merge(bead=bid, hive="myrepo", rm=False, molecule=False)

    out = "".join(capsys.readouterr())
    assert "mr-blk" in out and "KEPT OPEN" in out
    assert fakebd.beads["mr-1.1"]["status"] != "closed"
    assert fakebd.beads["mr-1.2"]["status"] == "closed"
    assert not _force_closes(fakebd, "mr-1.1")


def test_reconcile_closes_a_kept_open_bead_once_the_blocker_closes(hive, fakebd, capsys):
    """Re-running merge over the already-merged branch is the documented way out."""
    fakebd.seed("mr-42", title="t")
    _take_to_approved(hive, fakebd, "mr-42")
    fakebd.beads["mr-42"]["dependencies"] = [_blocks("mr-blk")]
    work.merge(bead="mr-42", hive="myrepo", rm=False, molecule=False)
    assert fakebd.beads["mr-42"]["status"] != "closed"

    work.merge(bead="mr-42", hive="myrepo", rm=False, molecule=False)  # still blocked
    assert fakebd.beads["mr-42"]["status"] != "closed"
    assert "mr-blk" in "".join(capsys.readouterr())

    fakebd.beads["mr-42"]["dependencies"][0]["status"] = "closed"
    work.merge(bead="mr-42", hive="myrepo", rm=False, molecule=False)
    assert fakebd.beads["mr-42"]["status"] == "closed"


def test_finish_keeps_epic_open_with_open_blocker(hive, fakebd, capsys):
    """Row: open blocker x molecule finish -> container lands, epic kept open, blocker named,
    swarm bead untouched; a re-run after the blocker closes reconciles and closes it."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.seed("mr-swarm", title="Swarm: mr-1", issue_type="molecule")
    fakebd.swarms = [{"id": "mr-swarm", "epic_id": "mr-1", "status": "active"}]
    fakebd.beads["mr-1"]["dependencies"] = [_blocks("mr-blk")]

    work.merge(bead="mr-1", hive="myrepo", molecule=True)  # exit 0

    out = "".join(capsys.readouterr())
    assert "mr-blk" in out and "KEPT OPEN" in out
    assert fakebd.beads["mr-1"]["status"] != "closed"
    assert fakebd.beads["mr-swarm"].get("status") != "closed"
    assert not _force_closes(fakebd, "mr-1")
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-1"
    )

    fakebd.beads["mr-1"]["dependencies"][0]["status"] = "closed"
    work.merge(bead="mr-1", hive="myrepo", molecule=True)  # reconcile
    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert fakebd.beads["mr-swarm"]["status"] == "closed"


def test_finish_closes_epic_when_blocker_is_closed(hive, fakebd):
    """Row: closed blocker x molecule finish -> closes as today."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["dependencies"] = [_blocks("mr-done", "closed")]

    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    assert fakebd.beads["mr-1"]["status"] == "closed"


def test_merge_group_keeps_only_the_blocked_member_open(hive, fakebd, capsys):
    """Row: open blocker x batch merge -> that member kept open and named, the rest closed."""
    _submit_and_approve_batch(hive, fakebd)
    fakebd.beads["mr-1.2"]["dependencies"] = [_blocks("mr-blk")]

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")  # exit 0

    out = "".join(capsys.readouterr())
    assert "mr-blk" in out and "KEPT OPEN" in out
    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.beads["mr-1.2"]["status"] != "closed"
    assert not _force_closes(fakebd, "mr-1.2")


# ---- review-label hygiene (bh-mgo3): clear stale review:pending on merge + backfill -------


def test_merge_clears_stale_review_pending_label(hive, fakebd):
    """Merging (and closing) a bead strips its review:pending label so closed work no longer
    pollutes review queries (bh-mgo3)."""
    fakebd.seed("mr-96", title="t")
    _take_to_approved(hive, fakebd, "mr-96")
    fakebd.beads["mr-96"]["labels"] = ["review:pending"]

    work.merge(bead="mr-96", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["mr-96"]["status"] == "closed"
    assert "review:pending" not in (fakebd.beads["mr-96"].get("labels") or [])


def test_backfill_strips_review_pending_from_closed_beads(hive, fakebd):
    """One-time backfill clears review:pending from every already-closed bead and leaves open
    in-review beads untouched, so a review:pending query returns only genuine work (bh-mgo3)."""
    fakebd.seed("old-1", title="a", status="closed", labels=["review:pending", "org:x"])
    fakebd.seed("old-2", title="b", status="closed", labels=["review:pending"])
    fakebd.seed("live-1", title="c", status="open", labels=["review:pending"])

    cleaned = work.backfill_stale_review_labels(hive.main)

    assert cleaned == 2
    assert fakebd.beads["old-1"]["labels"] == ["org:x"]  # non-review labels preserved
    assert "review:pending" not in (fakebd.beads["old-2"].get("labels") or [])
    assert fakebd.beads["live-1"]["labels"] == ["review:pending"]  # open bead untouched


def test_merge_otel_off_emits_no_span(hive, fakebd, monkeypatch):
    # Acceptance (otel off, the default): a real `ws work merge` lands exactly as before and
    # never builds a span — instrumentation is a zero-overhead no-op.
    monkeypatch.setattr(otel, "span", MagicMock(side_effect=AssertionError("no span when off")))
    fakebd.seed("mr-14", title="t")
    _take_to_approved(hive, fakebd, "mr-14")

    work.merge(bead="mr-14", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["mr-14"]["status"] == "closed"  # unchanged behavior


def test_merge_otel_on_emits_subprocess_and_verb_spans_and_metrics(hive, fakebd, monkeypatch):
    # Acceptance (otel on, mocked provider): a real `ws work merge` produces the verb span, the
    # subprocess (git) span at the run() seam, the merge-duration metric, and the lifecycle counter.
    fakebd.seed("mr-15", title="t")
    _take_to_approved(hive, fakebd, "mr-15")  # taken to approved with otel still off

    tracer = MagicMock(name="tracer")
    meter = MagicMock(name="meter")
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(otel, "get_tracer", lambda *a, **k: tracer)
    monkeypatch.setattr(otel, "get_meter", lambda *a, **k: meter)
    otel._instruments.clear()

    work.merge(bead="mr-15", hive="myrepo", rm=False, molecule=False)

    span_names = [c.args[0] for c in tracer.start_as_current_span.call_args_list]
    assert "work.merge" in span_names  # the verb span
    assert any(n.startswith("git") for n in span_names)  # ≥1 subprocess span at the run() seam

    # merge.duration is one of several flow histograms the seam now emits — assert it's present
    # (it's no longer the LAST create_histogram call now that cycle/stage/slot ride here too).
    hist_names = {c.args[0] for c in meter.create_histogram.call_args_list}
    assert "bh.work.merge.duration" in hist_names
    assert meter.create_histogram.return_value.record.call_count >= 1
    adds = meter.create_counter.return_value.add.call_args_list
    # All counters share one mocked instrument (merge.outcome rides here too) — pick the bead
    # transitions by their key. The bead id is no longer a metric attr; it rides the span instead.
    transitions = [
        c.args[1]["bh.bead.transition"] for c in adds if "bh.bead.transition" in c.args[1]
    ]
    assert "merged" in transitions
    assert not any("bh.bead" in c.args[1] for c in adds)  # bead id never on a metric point

    otel._instruments.clear()  # don't leak mocked instruments into later tests


def test_merge_refuses_open_gate(hive, fakebd):
    fakebd.seed("mr-11", title="t")
    work.claim(bead="mr-11", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-11"), "feat: x")
    work.submit(bead="mr-11", hive="myrepo")  # gate opened, NOT approved
    before = _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip()
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-11", hive="myrepo", rm=False, molecule=False)
    assert _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip() == before  # main untouched
    assert fakebd.beads["mr-11"]["status"] != "closed"


def test_merge_one_shot_override_cannot_bypass_review_gate(hive, fakebd):
    fakebd.seed("mr-override-review", title="t")
    work.claim(bead="mr-override-review", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-override-review"), "feat: x")
    work.submit(bead="mr-override-review", hive="myrepo")
    before = _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(
            bead="mr-override-review",
            hive="myrepo",
            rm=False,
            molecule=False,
            override_validation="gate infrastructure is broken",
            override_as="Alice Operator",
        )

    assert _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip() == before
    root = validation_records._validation_root(hive.main)
    assert not (root / "bypasses").exists()


def test_merge_one_shot_override_records_exact_landed_candidate(hive, fakebd, capsys):
    fakebd.seed("mr-override-merge", title="t")
    _take_to_approved(hive, fakebd, "mr-override-merge")

    work.merge(
        bead="mr-override-merge",
        hive="myrepo",
        rm=False,
        molecule=False,
        override_validation="combined gate is unavailable",
        override_as="Alice Operator",
    )

    assert "BYPASSED validation [merge]" in capsys.readouterr().out
    sha = _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip()
    tree = _git("rev-parse", "HEAD^{tree}", cwd=hive.main).stdout.strip()
    root = validation_records._validation_root(hive.main)
    [record] = (root / "bypasses").glob("*.json")
    stored = json.loads(record.read_text())
    assert stored["bead"] == "mr-override-merge"
    assert stored["phase"] == "merge"
    assert stored["sha"] == sha
    assert stored["tree"] == tree
    assert fakebd.beads["mr-override-merge"]["status"] == "closed"


def test_merge_refusal_enumerates_open_gates_by_kind(hive, fakebd, capsys):
    """The merge refusal names EVERY open gate by kind — review (not approved), security (needs
    a warden), other (id + reason snippet) — and stays BROAD: after review clears, a security
    gate alone still blocks (do not narrow the any-open-gate check) (bh-c3il)."""
    fakebd.seed("mr-163", title="t")
    work.claim(bead="mr-163", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-163"), "feat: x")
    work.submit(bead="mr-163", hive="myrepo")  # review gate open, NOT approved
    fakebd.gates.append(
        {
            "id": "sec9",
            "status": "open",
            "description": "blocks mr-163\n\nReason: security:secret-scan",
            "await_type": "human",
        }
    )
    fakebd.gates.append(
        {
            "id": "odd9",
            "status": "open",
            "description": "blocks mr-163\n\nReason: freeze window",
            "await_type": "human",
        }
    )

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-163", hive="myrepo", rm=False, molecule=False)
    err = capsys.readouterr().err
    assert "review gate" in err and "not approved" in err
    assert "security gate sec9" in err and "warden" in err
    assert "odd9" in err and "freeze window" in err

    # review approved → the security gate ALONE still blocks the merge (breadth preserved)
    fakebd.resolve_review("mr-163")
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-163", hive="myrepo", rm=False, molecule=False)
    err = capsys.readouterr().err
    assert "security gate sec9" in err and "review gate" not in err


def test_ad_hoc_review_prose_gate_is_not_a_review_gate(hive, fakebd, capsys):
    """A human checkpoint gate reasoned "review the rollout plan with ops" carries no hex sha, so
    it is classified ad-hoc — it is not a review gate to resolve, and the merge refusal lists it
    by id+reason as an ad-hoc gate, not a review gate (bh-n5z3.1)."""
    fakebd.seed("mr-164", title="t")
    work.claim(bead="mr-164", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-164"), "feat: x")
    fakebd.gates.append(
        {
            "id": "g0",
            "status": "open",
            "description": "blocks mr-164\n\nReason: review the rollout plan with ops",
            "await_type": "human",
        }
    )
    # a review-gate resolution passes it by (the approve refusal itself is a beadhive-core test)
    fakebd.resolve_review("mr-164")
    assert fakebd.gates[0]["status"] == "open"  # left standing, not resolved

    # merge refusal enumerates it as an ad-hoc gate (id + reason), not "review gate … not approved"
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-164", hive="myrepo", rm=False, molecule=False)
    err = capsys.readouterr().err
    assert "g0" in err and "review the rollout plan with ops" in err
    assert "not approved" not in err


def test_merge_refuses_changes_requested(hive, fakebd):
    fakebd.seed("mr-12", title="t")
    _take_to_approved(hive, fakebd, "mr-12")
    fakebd.states["mr-12"]["review"] = "changes-requested"  # bounced after approval
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)
    assert fakebd.beads["mr-12"]["status"] != "closed"


def test_merge_rm_removes_worktree(hive, fakebd):
    fakebd.seed("mr-13", title="t")
    _take_to_approved(hive, fakebd, "mr-13")
    assert _wt(hive, "mr-13").exists()
    work.merge(bead="mr-13", hive="myrepo", rm=True, molecule=False)
    assert not _wt(hive, "mr-13").exists()


# ---- rebase-then-retry conflict recovery -----------------------------------
#
# Two file-coupled-but-DAG-parallel beads. When the second's plain --no-ff merge conflicts, the
# merge verb attempts a bounded recovery: snapshot the bead branch, rebase it onto the newer base,
# and retry — landing the replayable case without hand serialization. A genuinely divergent edit
# stays a real conflict: it fails cleanly with the bead branch RESTORED, so work is never dropped.
#
# Note: modern git (ort) often auto-resolves the replayable "coupled" case at merge time, so the
# happy-path test asserts the acceptance-level property (both beads land, no manual step, nothing
# dropped) rather than which mechanism fired. The recovery orchestration itself (snapshot → rebase
# → restore) is exercised deterministically by the divergent-conflict test below.


def _set_line(wt, content, fname="shared.txt"):
    """Overwrite `fname` to `content` in the worktree and commit it (conventional subject)."""
    (Path(wt) / fname).write_text(content)
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", f"feat: set {content.strip()}", cwd=wt)


def _append(wt, line, fname="shared.txt"):
    """Append `line` to `fname` in the worktree and commit it (conventional subject)."""
    p = Path(wt) / fname
    p.write_text(p.read_text() + line)
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", f"feat: append {line.strip()}", cwd=wt)


def test_merge_lands_coupled_beads_without_manual_step(hive, fakebd):
    """Two coupled beads touch the same file: A adds a boilerplate line; B adds the same line
    (a patch git can replay-skip) plus its own unique line. Both land via the merger with no hand
    serialization — the second is recovered by rebase-retry when its plain merge conflicts — and
    no work is dropped: the final file carries A's line once and B's unique line, under a real
    --no-ff bubble. (HOME is isolated by the fixture so git config can't perturb the merge.)"""
    _commit(hive.main, "L0\n", fname="shared.txt")  # shared base so beads append (not add/add)
    fakebd.seed("mr-20", title="t")
    fakebd.seed("mr-21", title="t")
    # Claim BOTH before either merges, so they fork off the SAME base.
    work.claim(bead="mr-20", as_="", hive="myrepo")
    work.claim(bead="mr-21", as_="", hive="myrepo")
    _append(_wt(hive, "mr-20"), "shared\n")  # bead A adds the boilerplate line
    _append(_wt(hive, "mr-21"), "shared\n")  # bead B adds the SAME line (replay-skippable patch)…
    _append(_wt(hive, "mr-21"), "bonly\n")  # …plus its own unique change
    work.submit(bead="mr-20", hive="myrepo")
    fakebd.approve("mr-20")
    work.submit(bead="mr-21", hive="myrepo")
    fakebd.approve("mr-21")

    work.merge(bead="mr-20", hive="myrepo", rm=False, molecule=False)
    work.merge(bead="mr-21", hive="myrepo", rm=False, molecule=False)

    shared = (hive.main / "shared.txt").read_text()
    assert "bonly" in shared  # bead B's unique work landed
    assert shared.count("shared") == 1  # A's coupled line is present exactly once (no dup, no loss)
    # history preserved: the second bead landed as a real --no-ff merge bubble
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == "chore(merge): bead mr-21"
    )
    parents = _git("rev-list", "--parents", "-n", "1", "HEAD", cwd=hive.main).stdout.split()
    assert len(parents) == 3  # merge commit + two parents
    assert fakebd.beads["mr-21"]["status"] == "closed"


def test_merge_real_conflict_fails_clean_and_restores_branch(hive, fakebd):
    """Two beads edit the SAME line divergently — a real conflict the rebase can't resolve. The
    recovery path runs (a `.premerge-*` snapshot is taken, the rebase is attempted and fails), then
    the merge fails non-zero with main untouched, the bead not closed, and the bead branch restored
    to its pre-rebase tip (work never dropped). bh-2p6w: the merger has no write authority to
    hand-resolve the conflict, so the escalation is also RECORDED + ROUTABLE bd state — a note
    naming the conflicted path plus a bounce to review=changes-requested — not just this
    function's own stderr transcript."""
    _commit(hive.main, "base\n", fname="shared.txt")
    fakebd.seed("mr-30", title="t")
    fakebd.seed("mr-31", title="t")
    work.claim(bead="mr-30", as_="", hive="myrepo")
    work.claim(bead="mr-31", as_="", hive="myrepo")
    _set_line(_wt(hive, "mr-30"), "X\n")  # both rewrite the one line they share, divergently
    _set_line(_wt(hive, "mr-31"), "Y\n")
    work.submit(bead="mr-30", hive="myrepo")
    fakebd.approve("mr-30")
    work.submit(bead="mr-31", hive="myrepo")
    fakebd.approve("mr-31")

    work.merge(bead="mr-30", hive="myrepo", rm=False, molecule=False)  # clean → base has X

    main_tip = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    branch_tip = _git("rev-parse", "wt/bead/issue/mr-31", cwd=hive.main).stdout.strip()
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-31", hive="myrepo", rm=False, molecule=False)

    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_tip  # main untouched
    # the bead branch is restored to its exact pre-merge tip, still carrying its divergent change
    assert _git("rev-parse", "wt/bead/issue/mr-31", cwd=hive.main).stdout.strip() == branch_tip
    assert _git("show", "wt/bead/issue/mr-31:shared.txt", cwd=hive.main).stdout.strip() == "Y"
    # the recovery path was entered: a pre-merge snapshot of the bead branch exists
    branches = _git("branch", "--list", "wt/bead/issue/mr-31.premerge-*", cwd=hive.main).stdout
    assert "premerge" in branches
    assert fakebd.beads["mr-31"]["status"] != "closed"
    assert fakebd.did("merge-slot", "release")  # slot freed even on the failing path
    # bh-2p6w: the conflict is now RECORDED state, not just prose — a routable bounce naming the
    # conflicted path, so a dispatcher (or `bh work resume mr-31`) can act on it without having
    # read the merger's own terminal output.
    assert fakebd.states["mr-31"]["review"] == "changes-requested"
    note_calls = [args for _actor, args in fakebd.calls if args[:2] == ["note", "mr-31"]]
    assert note_calls and "shared.txt" in " ".join(note_calls[0])


def test_merge_unrelated_untracked_file_preserves_approved_review(hive, fakebd, capsys):
    fakebd.seed("mr-33", title="t")
    _take_to_approved(hive, fakebd, "mr-33")
    fakebd.states["mr-33"]["review"] = "approved"
    branch = "wt/bead/issue/mr-33"
    common = _git("merge-base", "main", branch, cwd=hive.main).stdout.strip()
    merge_tree = _git("merge-tree", common, "main", branch, cwd=hive.main)
    assert merge_tree.returncode == 0 and "<<<<<<<" not in merge_tree.stdout
    operator_file = hive.main / "operator-scratch.txt"
    assert not _git(
        "ls-tree", "--name-only", branch, "--", operator_file.name, cwd=hive.main
    ).stdout
    operator_file.write_text("untracked operator work")
    _git("checkout", "-qb", "operator-stale-checkout", cwd=hive.main)
    assert _git("status", "--porcelain", "--untracked-files=all", cwd=hive.main).stdout == (
        "?? operator-scratch.txt\n"
    )
    work.merge(bead="mr-33", hive="myrepo", rm=False, molecule=False)
    assert fakebd.states["mr-33"]["review"] == "approved"
    assert fakebd.beads["mr-33"]["status"] == "closed"
    assert operator_file.read_text() == "untracked operator work"


def test_merge_stale_branch_does_not_restore_deleted_untracked_path(hive, fakebd):
    removed = hive.main / "removed.txt"
    removed.write_text("old tracked content")
    _git("add", "removed.txt", cwd=hive.main)
    _git("commit", "-qm", "feat: add removable file", cwd=hive.main)
    fakebd.seed("mr-39", title="t")
    _take_to_approved(hive, fakebd, "mr-39")
    fakebd.states["mr-39"]["review"] = "approved"
    _git("rm", "removed.txt", cwd=hive.main)
    _git("commit", "-qm", "fix: remove stale file", cwd=hive.main)
    removed.write_text("operator replacement")
    assert (
        "?? removed.txt\n"
        in _git("status", "--porcelain", "--untracked-files=all", cwd=hive.main).stdout
    )

    work.merge(bead="mr-39", hive="myrepo", rm=False, molecule=False)

    assert removed.read_text() == "operator replacement"
    assert fakebd.states["mr-39"]["review"] == "approved"
    assert fakebd.beads["mr-39"]["status"] == "closed"
    assert _git("show", "main:change.txt", cwd=hive.main).stdout.strip() == "feat: the change"


@pytest.mark.parametrize("ignored", [False, True])
def test_merge_directory_rename_refuses_actual_destination_collision(hive, fakebd, capsys, ignored):
    _git("config", "merge.directoryRenames", "true", cwd=hive.main)
    old = hive.main / "old"
    old.mkdir()
    (old / "tracked.txt").write_text("ancestor")
    _git("add", "-A", cwd=hive.main)
    _git("commit", "-qm", "feat: old directory", cwd=hive.main)

    fakebd.seed("mr-rename", title="t")
    work.claim(bead="mr-rename", as_="", hive="myrepo")
    child = _wt(hive, "mr-rename")
    (child / "old" / "added.txt").write_text("reviewed child")
    _git("add", "-A", cwd=child)
    _git("commit", "-qm", "feat: add child file", cwd=child)
    work.submit(bead="mr-rename", hive="myrepo")
    fakebd.approve("mr-rename")
    fakebd.states["mr-rename"]["review"] = "approved"

    _git("mv", "old", "new", cwd=hive.main)
    _git("commit", "-qm", "refactor: rename directory", cwd=hive.main)
    if ignored:
        (hive.main / ".git" / "info" / "exclude").write_text("new/added.txt\n")
    operator_file = hive.main / "new" / "added.txt"
    operator_file.write_text("operator property")
    tip = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-rename", hive="myrepo", rm=False, molecule=False)

    err = capsys.readouterr().err
    assert "untracked path collides" in err and "new/added.txt" in err
    assert operator_file.read_text() == "operator property"
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == tip
    assert fakebd.states["mr-rename"]["review"] == "approved"


def test_merge_colliding_untracked_file_names_path_and_keeps_review(hive, fakebd, capsys):
    fakebd.seed("mr-34", title="t")
    _take_to_approved(hive, fakebd, "mr-34")
    fakebd.states["mr-34"]["review"] = "approved"
    operator_file = hive.main / "change.txt"
    operator_file.write_text("operator work")
    tip = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-34", hive="myrepo", rm=False, molecule=False)

    err = capsys.readouterr().err
    assert "untracked path collides" in err and operator_file.name in err
    assert operator_file.read_text() == "operator work"
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == tip
    assert fakebd.states["mr-34"]["review"] == "approved"


def test_merge_ignored_colliding_file_preserves_operator_property(hive, fakebd, capsys):
    fakebd.seed("mr-36", title="t")
    _take_to_approved(hive, fakebd, "mr-36")
    fakebd.states["mr-36"]["review"] = "approved"
    (hive.main / ".git" / "info" / "exclude").write_text("change.txt\n")
    operator_file = hive.main / "change.txt"
    operator_file.write_text("ignored operator work")
    assert "change.txt" not in _git("status", "--porcelain", cwd=hive.main).stdout

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-36", hive="myrepo", rm=False, molecule=False)

    err = capsys.readouterr().err
    assert "untracked path collides" in err and "change.txt" in err
    assert operator_file.read_text() == "ignored operator work"
    assert fakebd.states["mr-36"]["review"] == "approved"


def test_merge_untracked_directory_colliding_with_incoming_file(hive, fakebd, capsys):
    fakebd.seed("mr-37", title="t")
    _take_to_approved(hive, fakebd, "mr-37")
    operator_file = hive.main / "change.txt" / "operator.txt"
    operator_file.parent.mkdir()
    operator_file.write_text("operator work")

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-37", hive="myrepo", rm=False, molecule=False)

    err = capsys.readouterr().err
    assert "untracked path collides" in err and "change.txt/operator.txt" in err
    assert operator_file.read_text() == "operator work"


def test_merge_untracked_file_colliding_with_incoming_directory(hive, fakebd, capsys):
    fakebd.seed("mr-38", title="t")
    work.claim(bead="mr-38", as_="", hive="myrepo")
    target = _wt(hive, "mr-38")
    new_file = target / "incoming" / "child.txt"
    new_file.parent.mkdir()
    new_file.write_text("reviewed work")
    _git("add", "-A", cwd=target)
    _git("commit", "-qm", "feat: nested change", cwd=target)
    work.submit(bead="mr-38", hive="myrepo")
    fakebd.approve("mr-38")
    operator_file = hive.main / "incoming"
    operator_file.write_text("operator work")

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-38", hive="myrepo", rm=False, molecule=False)

    err = capsys.readouterr().err
    assert "untracked path collides" in err and "incoming" in err
    assert operator_file.read_text() == "operator work"


@pytest.mark.parametrize("staged", [False, True])
def test_merge_tracked_change_still_refuses_without_bouncing_review(hive, fakebd, capsys, staged):
    fakebd.seed("mr-35", title="t")
    _take_to_approved(hive, fakebd, "mr-35")
    fakebd.states["mr-35"]["review"] = "approved"
    readme = hive.main / "README.md"
    readme.write_text("operator edit")
    if staged:
        _git("add", "README.md", cwd=hive.main)
    tip = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-35", hive="myrepo", rm=False, molecule=False)

    err = capsys.readouterr().err
    assert "tracked changes block the merge" in err and "README.md" in err
    assert readme.read_text() == "operator edit"
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == tip
    assert fakebd.states["mr-35"]["review"] == "approved"


def test_successful_merge_close_reaps_refine_and_premerge_backups(hive, fakebd):
    fakebd.seed("mr-32", title="t")
    work.claim(bead="mr-32", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-32"), "feat: the change")
    branch = "wt/bead/issue/mr-32"
    backups = [
        f"{branch}.refine-20260902T031122Z",
        f"{branch}.premerge-20260902T031123Z-abcd",
    ]
    for backup in backups:
        _git("branch", backup, cwd=hive.main)
    work.submit(bead="mr-32", hive="myrepo")
    # Submit accepts/reaps refine, while premerge remains until merge acceptance.
    assert not _git("branch", "--list", backups[0], cwd=hive.main).stdout.strip()
    assert _git("branch", "--list", backups[1], cwd=hive.main).stdout.strip()
    fakebd.approve("mr-32")

    work.merge(bead="mr-32", hive="myrepo", rm=False, molecule=False)

    assert all(not _git("branch", "--list", b, cwd=hive.main).stdout.strip() for b in backups)


# ---- commit-flow metrics at the merge seam (hqfy.2) ------------------------


def _otel_meter_on(monkeypatch):
    """Force otel on with a mocked tracer + meter (the SDK isn't installed in the test env)."""
    tracer = MagicMock(name="tracer")
    meter = MagicMock(name="meter")
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(otel, "get_tracer", lambda *a, **k: tracer)
    monkeypatch.setattr(otel, "get_meter", lambda *a, **k: meter)
    otel._instruments.clear()
    return meter


def _iso_ago(**kw):
    dt = datetime.datetime.now(datetime.UTC) - datetime.timedelta(**kw)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_merge_emits_slot_cycle_stage_outcome_metrics(hive, fakebd, monkeypatch):
    """The happy merge seam emits slot wait/hold, cycle_time(+active), the coding/review_wait/
    merge_latency stage breakdown and a merge.outcome counter — bounded attrs only, no bead id."""
    fakebd.seed("mr-40", title="t")
    _take_to_approved(hive, fakebd, "mr-40")
    # at-merge bd reads: created/started on the bead, a review→pending + changes-requested event,
    # and a resolved review gate (reason 'review <sha>').
    fakebd.beads["mr-40"].update(created_at=_iso_ago(hours=2), started_at=_iso_ago(hours=1))
    fakebd.beads["mr-40.e1"] = {
        "id": "mr-40.e1",
        "parent": "mr-40",
        "issue_type": "event",
        "title": "set-state review=pending",
        "created_at": _iso_ago(minutes=40),
    }
    fakebd.beads["mr-40.e2"] = {
        "id": "mr-40.e2",
        "parent": "mr-40",
        "issue_type": "event",
        "title": "review=changes-requested",
        "created_at": _iso_ago(minutes=50),  # an earlier round: the resubmit followed it
    }
    # the review gate submit opened + approve resolved carries the resolution timestamp
    fakebd.gates[0].update(
        status="closed",
        closed_at=_iso_ago(minutes=10),
        close_reason="approved by review/default",
    )

    meter = _otel_meter_on(monkeypatch)
    work.merge(bead="mr-40", hive="myrepo", rm=False, molecule=False)

    hist_names = {c.args[0] for c in meter.create_histogram.call_args_list}
    assert {
        "bh.work.merge_slot.wait",
        "bh.work.merge_slot.hold",
        "bh.work.cycle_time",
        "bh.work.cycle_time.active",
        "bh.work.stage.coding",
        "bh.work.stage.review_wait",
        "bh.work.stage.merge_latency",
    } <= hist_names
    adds = meter.create_counter.return_value.add.call_args_list
    outcomes = [c.args[1] for c in adds if "bh.merge.how" in c.args[1]]
    assert len(outcomes) == 1
    assert outcomes[0]["bh.merge.kind"] == "bead" and outcomes[0]["bh.hive"] == "mr"
    assert outcomes[0]["bh.merge.how"] in ("clean", "rebased", "union")
    assert all("bh.bead" not in c.args[1] and "bh.epic" not in c.args[1] for c in adds)
    otel._instruments.clear()


def test_merge_bd_read_failure_does_not_block_merge(hive, fakebd, monkeypatch):
    """A bead with NO timestamps/events/gate (the at-merge reads come back empty) still merges and
    closes — the flow metrics are best-effort and never block the land."""
    fakebd.seed("mr-45", title="t")
    _take_to_approved(hive, fakebd, "mr-45")  # no created_at/started_at/events seeded
    _otel_meter_on(monkeypatch)
    work.merge(bead="mr-45", hive="myrepo", rm=False, molecule=False)
    assert fakebd.beads["mr-45"]["status"] == "closed"  # merge succeeded regardless
    otel._instruments.clear()


def test_merge_conflict_emits_conflict_outcome(hive, fakebd, monkeypatch):
    """A real conflict bumps the merge.outcome counter with how=conflict BEFORE the raise."""
    _commit(hive.main, "base\n", fname="shared.txt")
    fakebd.seed("mr-30", title="t")
    fakebd.seed("mr-31", title="t")
    work.claim(bead="mr-30", as_="", hive="myrepo")
    work.claim(bead="mr-31", as_="", hive="myrepo")
    _set_line(_wt(hive, "mr-30"), "X\n")
    _set_line(_wt(hive, "mr-31"), "Y\n")
    work.submit(bead="mr-30", hive="myrepo")
    fakebd.approve("mr-30")
    work.submit(bead="mr-31", hive="myrepo")
    fakebd.approve("mr-31")
    work.merge(bead="mr-30", hive="myrepo", rm=False, molecule=False)  # clean → base has X

    meter = _otel_meter_on(monkeypatch)
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-31", hive="myrepo", rm=False, molecule=False)  # real conflict

    adds = meter.create_counter.return_value.add.call_args_list
    outcomes = [c.args[1] for c in adds if "bh.merge.how" in c.args[1]]
    assert any(o["bh.merge.how"] == "conflict" and o["bh.merge.kind"] == "bead" for o in outcomes)
    otel._instruments.clear()


def test_check_emits_validation_duration(hive, fakebd, monkeypatch):
    fakebd.seed("mr-60", title="t")
    work.claim(bead="mr-60", as_="", hive="myrepo")
    meter = _otel_meter_on(monkeypatch)
    work.check(bead="mr-60", hive="myrepo")
    records = meter.create_histogram.return_value.record.call_args_list
    vd = [
        c.args[1]
        for c in records
        if c.args[1].get("bh.work.phase") == "check" and "bh.validation.result" in c.args[1]
    ]
    assert vd and vd[0]["bh.validation.result"] == "pass" and vd[0]["bh.hive"] == "mr"
    assert "bh.bead" not in vd[0]
    hist_names = {c.args[0] for c in meter.create_histogram.call_args_list}
    assert "bh.work.validation.duration" in hist_names
    otel._instruments.clear()


def test_submit_emits_validation_duration(hive, fakebd, monkeypatch):
    fakebd.seed("mr-61", title="t")
    work.claim(bead="mr-61", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-61"), "feat: x")
    meter = _otel_meter_on(monkeypatch)
    work.submit(bead="mr-61", hive="myrepo")
    records = meter.create_histogram.return_value.record.call_args_list
    vd = [
        c.args[1]
        for c in records
        if c.args[1].get("bh.work.phase") == "submit" and "bh.validation.result" in c.args[1]
    ]
    assert vd and vd[0]["bh.validation.result"] == "pass" and vd[0]["bh.hive"] == "mr"
    otel._instruments.clear()


# ---- molecule-aware base (two-level integration) ---------------------------
#
# A bead id `mr-1.1` has epic `mr-1`; when `wt/bead/epic/mr-1` exists in the main clone the
# molecule was kicked off, so the bead measures + merges against it (not `main`). A bead
# with no `.` (mr-10 above) has no molecule and still targets `main` — see the merge tests above.


def _mol_branch(hive, epic, extra_subject=""):
    """Create the container integration branch `wt/bead/epic/<epic>` off main. With
    commit ahead of main so the molecule diverges and the resolved base is observable."""
    _git("branch", f"wt/bead/epic/{epic}", "main", cwd=hive.main)
    if extra_subject:
        _git("checkout", "-q", f"wt/bead/epic/{epic}", cwd=hive.main)
        _commit(hive.main, extra_subject, fname="mol.txt")
        _git("checkout", "-q", "main", cwd=hive.main)


def _wt_of(hive, bead):
    """Worktree dir for a (possibly dotted) bead — the leaf is sanitized (mr-1.1 -> mr-1-1)."""
    return hive.wts / "github" / "myorg" / "myrepo" / registry.sanitize(bead)


def test_merge_lands_bead_into_molecule_not_main(hive, fakebd):
    """A bead in a kicked-off molecule merges into its container --no-ff; main stays untouched."""
    _mol_branch(hive, "mr-1")
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    # the bead landed on wt/bead/epic/mr-1, not main — the molecule assembles in isolation
    mol = "wt/bead/epic/mr-1"
    mol_tip_subject = _git("log", "-1", "--format=%s", mol, cwd=hive.main).stdout.strip()
    assert mol_tip_subject == "chore(merge): bead mr-1.1"
    parents = _git("rev-list", "--parents", "-n", "1", mol, cwd=hive.main).stdout.split()
    assert len(parents) == 3  # merge commit + two parents (--no-ff)
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before  # main untouched
    assert fakebd.beads["mr-1.1"]["status"] == "closed"


def test_merge_is_idempotent_over_an_already_landed_bead(hive, fakebd, capsys):
    """bh-lvqs: a SECOND merge over an already-landed branch reconciles instead of bouncing.

    The incident this guards: the first run merged and then died before closing the bead, leaving
    the code on the base and the tracker saying in-progress. Re-running merge found zero commits
    over the base — correctly, the first run had landed them — and refused with "no commits over
    the integration branch — nothing to submit — bounce back for self-refine", advice that means
    re-doing work already on the branch. The re-run must now exit 0 and finish the bookkeeping."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)
    mol_tip = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()

    fakebd.beads["mr-1.1"]["status"] = "in_progress"  # the bookkeeping half did not run
    capsys.readouterr()

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)  # must NOT raise

    assert "already merged" in capsys.readouterr().out
    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    # reconciled, not re-merged: the base did not move
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == mol_tip


def test_merge_reconciles_already_landed_bead_even_when_postland_bounced(hive, fakebd, capsys):
    """A shared-main post-land failure records changes-requested, but cannot un-land code.

    A retry must close that already-contained branch rather than rejecting the stale review
    state before it can reach the reconciliation path.
    """
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)
    mol_tip = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()
    fakebd.beads["mr-1.1"]["status"] = "in_progress"
    fakebd.states["mr-1.1"]["review"] = "changes-requested"
    capsys.readouterr()

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert "already merged" in capsys.readouterr().out
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == mol_tip


def test_merge_refuses_changes_requested_work_that_is_not_already_landed(hive, fakebd, capsys):
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.states["mr-1.1"]["review"] = "changes-requested"

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    assert "changes-requested" in capsys.readouterr().err
    assert fakebd.beads["mr-1.1"]["status"] != "closed"


def _land_child_then_forget_bubble(hive, fakebd, bead="mr-1.1"):
    """Merge `bead` into wt/bead/epic/mr-1, then rewind the tracker to a pre-0.22.4 legacy shape:
    in_progress, review bounced, and the bubble sha absent from `git.commits` (bh-ubxn1)."""
    _mol_branch(hive, "mr-1")
    fakebd.seed(bead, title="t")
    work.claim(bead=bead, as_="", hive="myrepo")
    _commit(_wt_of(hive, bead), "feat: the change")
    work.submit(bead=bead, hive="myrepo")
    fakebd.approve(bead)
    work.merge(bead=bead, hive="myrepo", rm=False, molecule=False)
    bubble = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()
    fakebd.beads[bead]["metadata"]["git.commits"] = json.dumps(
        [sha for sha in _linkage(fakebd, bead) if sha != bubble]
    )
    fakebd.beads[bead]["status"] = "in_progress"
    return bubble


def test_merge_attributes_own_bubble_missing_from_linkage(hive, fakebd, capsys):
    """bh-ubxn1 case 1 (bh-9qg02 / bh-p3lg5): the bead's own `chore(merge): bead <id>` bubble is
    on the base, but its sha never reached `git.commits`. The bubble names this bead and merges
    this branch tip, so it attributes the landing: reconcile and close, never bounce."""
    bubble = _land_child_then_forget_bubble(hive, fakebd)
    capsys.readouterr()

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    assert "already merged" in capsys.readouterr().out
    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.states.get("mr-1.1", {}).get("review") != "changes-requested"
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == bubble


def test_merge_attributes_legacy_merge_subject_bubble(hive, fakebd, capsys):
    """A pre-convention `merge <id>` bubble (main e4ab0d52) is the same attribution evidence."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    _git("checkout", "-q", "wt/bead/epic/mr-1", cwd=hive.main)
    _git("merge", "-q", "--no-ff", "wt/bead/issue/mr-1.1", "-m", "merge mr-1.1", cwd=hive.main)
    _git("checkout", "-q", "main", cwd=hive.main)
    fakebd.states["mr-1.1"]["review"] = "changes-requested"
    capsys.readouterr()

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    assert "already merged" in capsys.readouterr().out
    assert fakebd.beads["mr-1.1"]["status"] == "closed"


def test_merge_counts_branch_whose_tip_is_its_own_bubble_as_contained(hive, fakebd, capsys):
    """bh-ubxn1 case 2 (bh-8mm0v): the branch was moved onto its own merge bubble, which sits on
    main's FIRST-parent chain — ancestry-only `landed_via_merge` reads that as never-implemented,
    so the stale review=changes-requested refused the retry. The tip is this bead's bubble."""
    fakebd.seed("mr-8", title="t")
    work.claim(bead="mr-8", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-8"), "fix: the change")
    work.submit(bead="mr-8", hive="myrepo")
    fakebd.approve("mr-8")
    work.merge(bead="mr-8", hive="myrepo", rm=False, molecule=False)
    bubble = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    _git("reset", "-q", "--hard", bubble, cwd=_wt(hive, "mr-8"))
    fakebd.beads["mr-8"]["metadata"]["git.commits"] = json.dumps(
        [sha for sha in _linkage(fakebd, "mr-8") if sha != bubble]
    )
    fakebd.beads["mr-8"]["status"] = "in_progress"
    fakebd.states["mr-8"]["review"] = "changes-requested"
    capsys.readouterr()

    work.merge(bead="mr-8", hive="myrepo", rm=False, molecule=False)

    assert "already merged" in capsys.readouterr().out
    assert fakebd.beads["mr-8"]["status"] == "closed"
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == bubble


@pytest.mark.parametrize("linked_bubble", [True, False])
def test_remerge_of_closed_container_child_is_a_noop(hive, fakebd, capsys, linked_bubble):
    """bh-ubxn1 case 3 (bh-32379 into wt/bead/epic/bh-qlgmm): re-running merge over a CLOSED,
    merged child reports already merged and never writes review state — with or without the
    bubble in its linkage, and even after the container's epic has closed."""
    bubble = _land_child_then_forget_bubble(hive, fakebd)
    if linked_bubble:
        fakebd.beads["mr-1.1"]["metadata"]["git.commits"] = json.dumps(
            [*_linkage(fakebd, "mr-1.1"), bubble]
        )
    fakebd.beads["mr-1.1"].update(status="closed", close_reason="merged")
    fakebd.seed("mr-1", title="epic", issue_type="epic", status="closed")
    calls_before = len(fakebd.calls)
    capsys.readouterr()

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    assert "already merged on wt/bead/epic/mr-1" in capsys.readouterr().out
    assert fakebd.states.get("mr-1.1", {}).get("review") != "changes-requested"
    assert not any(
        "set-state" in args or "update" in args for _actor, args in fakebd.calls[calls_before:]
    )


def test_concurrent_remerge_after_first_run_closed_is_a_noop(hive, fakebd, capsys, monkeypatch):
    """The bh-32379 race: the second run read the bead before the first run linked and closed it.
    Its stale snapshot must neither bounce the now-closed bead nor close it twice."""
    _land_child_then_forget_bubble(hive, fakebd)
    real_slot = work.work_group.merge_slot

    @contextlib.contextmanager
    def first_run_finishes(main, attrs, **kwargs):
        fakebd.beads["mr-1.1"].update(status="closed", close_reason="merged")
        with real_slot(main, attrs, **kwargs):
            yield

    monkeypatch.setattr(work.work_group, "merge_slot", first_run_finishes)
    calls_before = len(fakebd.calls)
    capsys.readouterr()

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    assert "already merged" in capsys.readouterr().out
    assert fakebd.states.get("mr-1.1", {}).get("review") != "changes-requested"
    assert not any(
        ("close" in args or "set-state" in args) and "mr-1.1" in args
        for _actor, args in fakebd.calls[calls_before:]
    )


def test_merge_still_refuses_closing_another_childs_identical_commit(hive, fakebd, capsys):
    """The attribution relaxation must keep the shared-commit guard: child 2's branch is the very
    commit child 1 landed, but the only bubble names child 1 — bounce child 2, never close it."""
    _mol_branch(hive, "mr-1")
    for child in ("mr-1.1", "mr-1.2"):
        fakebd.seed(child, title=child)
        work.claim(bead=child, as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    shared = _git("rev-parse", "HEAD", cwd=_wt_of(hive, "mr-1.1")).stdout.strip()
    _git("reset", "-q", "--hard", shared, cwd=_wt_of(hive, "mr-1.2"))
    for child in ("mr-1.1", "mr-1.2"):
        work.submit(bead=child, hive="myrepo")
        fakebd.approve(child)
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)
    assert shared in _linkage(fakebd, "mr-1.2")
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.2", hive="myrepo", rm=False, molecule=False)

    assert "zero-delta" in capsys.readouterr().err
    assert fakebd.beads["mr-1.2"]["status"] != "closed"
    assert fakebd.states["mr-1.2"]["review"] == "changes-requested"


def test_merge_over_already_landed_bead_never_advises_redoing_the_work(hive, fakebd, capsys):
    """bh-lvqs acceptance (3): no text tells the operator to bounce/self-refine work already on the
    base. The wording IS the defect — a correct exit code with the old message still cost a
    re-implementation."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)
    fakebd.beads["mr-1.1"]["status"] = "in_progress"
    capsys.readouterr()

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    captured = capsys.readouterr()
    combined = captured.out + captured.err
    for forbidden in ("self-refine", "nothing to submit", "bounce back"):
        assert forbidden not in combined, f"re-merge advised {forbidden!r} over landed work"


def test_merge_still_bounces_a_branch_that_was_never_implemented(hive, fakebd, capsys):
    """bh-lvqs acceptance (2): the genuinely-empty case keeps the old refusal.

    This is the half that makes the fix safe, and the easy one to break: a freshly-claimed branch
    points AT its base, and a commit is its own ancestor — so an ancestry test alone calls unwritten
    work 'already landed' and would close the bead."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")  # claimed; nothing ever committed

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    assert "nothing to submit" in capsys.readouterr().err
    assert fakebd.beads["mr-1.1"]["status"] != "closed"  # unwritten work is never closed


def test_merge_group_is_idempotent_over_an_already_landed_batch(hive, fakebd, capsys):
    """bh-lvqs acceptance (5b): the batch path reconciles every member on a re-run.

    Larger blast radius than the bead case — a batch strands N beads — and the message it replaces
    sent the operator hunting for the commits on another branch to cherry-pick back, which would
    duplicate work already on the base."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:samefile"])
    work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")
    batch_wt = hive.wts / "github" / "myorg" / "myrepo" / "batch-samefile"
    _commit(batch_wt, "feat: a")
    _commit(batch_wt, "fix: b", fname="second.txt")
    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    base_tip = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()

    for m in ("mr-1.1", "mr-1.2"):  # the bookkeeping half did not run
        fakebd.beads[m]["status"] = "in_progress"
    capsys.readouterr()

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")  # must NOT raise

    assert "already merged" in capsys.readouterr().out
    assert all(fakebd.beads[m]["status"] == "closed" for m in ("mr-1.1", "mr-1.2"))
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == base_tip


def test_submit_measures_history_against_molecule(hive, fakebd):
    """submit's history guard is computed against the container `wt/bead/epic/<epic>`: a noisy
    molecule branch stays out of the bead's range, so submit passes. Measured against main the same
    range would drag in that non-conventional commit and be rejected — so a green submit proves
    the molecule-aware base."""
    _mol_branch(hive, "mr-1", extra_subject="wip molecule scratch")  # mol = main + a noisy commit
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    wt = _wt_of(hive, "mr-1.1")
    # The bead forks off the molecule tip (start-point threading is a sibling bead's job; here we
    # only exercise which base work.py measures against).
    _git("reset", "--hard", "wt/bead/epic/mr-1", cwd=wt)
    _commit(wt, "feat: the change")

    work.submit(bead="mr-1.1", hive="myrepo")  # raises if measured against main (noisy range)

    assert fakebd.states["mr-1.1"]["review"] == "pending"


def test_show_measures_against_molecule(hive, fakebd, capsys):
    """show renders base..branch against the molecule tip, not main, when the container exists."""
    _mol_branch(hive, "mr-1", extra_subject="wip molecule scratch")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    wt = _wt_of(hive, "mr-1.1")
    _git("reset", "--hard", "wt/bead/epic/mr-1", cwd=wt)
    _commit(wt, "feat: the change")

    capsys.readouterr()  # drain claim/setup chatter so only show's JSON remains
    work.show(bead="mr-1.1", view=["log"], json_out=True, hive="myrepo")

    payload = json.loads(capsys.readouterr().out.strip())
    mol_tip = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()
    assert payload["base"] == mol_tip[:7]  # forked off the molecule, so base == mol tip


# ---- merge --molecule (the wrap-up / land verb) ----------------------------
#
# When the molecule is whole, `ws work merge <epic> --molecule` collapses the assembled
# `wt/bead/epic/<epic>` (holding the per-bead --no-ff merges) onto the hive integration branch
# as ONE --no-ff bubble, closes the epic, and deletes the branch — the two-level AGF integration
# shape.


def _land_two_bead_molecule(hive, fakebd, epic="mr-1"):
    """Build a complete molecule: kick off the container, then claim→commit→submit→approve→merge two
    child beads INTO it. Leaves the epic open with both children closed, ready to land."""
    _mol_branch(hive, epic)
    fakebd.seed(epic, title="epic")
    for bid in (f"{epic}.1", f"{epic}.2"):
        fakebd.seed(bid, title="t", parent=epic)
        work.claim(bead=bid, as_="", hive="myrepo")
        _commit(_wt_of(hive, bid), f"feat: {bid}")
        work.submit(bead=bid, hive="myrepo")
        fakebd.approve(bid)
        work.merge(bead=bid, hive="myrepo", rm=False, molecule=False)


def _start_epic(hive, fakebd, epic, dispatcher):
    fakebd.seed(epic, title="epic", issue_type="epic")
    fakebd.states[epic] = {"kickoff": "approved"}
    work.start(epic=epic, as_=dispatcher, hive="myrepo")


def _start_and_land_children(hive, fakebd, epic="mr-epic", count=6, dispatcher="disp/lead"):
    """Assemble a real epic seat whose reviewed child topology exceeds the leaf limit."""
    _start_epic(hive, fakebd, epic, dispatcher)
    for index in range(1, count + 1):
        _land_epic_child(hive, fakebd, epic, index)
    return worktree.locate(config.load(), "myrepo", epic, kind="epic")[2]


def _land_epic_child(hive, fakebd, epic, index):
    child = f"{epic}.{index}"
    fakebd.seed(child, title=f"child {index}", parent=epic)
    work.claim(bead=child, as_="dev/child", hive="myrepo")
    _commit(_wt_of(hive, child), f"feat: {child}", fname=f"child-{index}.txt")
    work.submit(bead=child, as_="dev/child", hive="myrepo")
    fakebd.resolve_review(child)
    work.merge(bead=child, hive="myrepo", rm=False, molecule=False)
    return child


# ---- session templates for the landed-molecule setups (bh-gb56v) ------------
#
# Landing a molecule through real claims, submits and merges is the setup of the topology tests,
# not their subject, and it is identical across them. `_from_template` runs a chain of setup
# steps once per worker on a fixed live root, snapshots the universe (the test's `tmp_path` hive
# and its BH_HOME) after every step, and restores a byte-identical copy for each later test
# together with the FakeBd state and the output the steps printed. Git stays real throughout.

#: The epic the templated topology tests share, so one landed molecule serves all of them.
_TEMPLATE_EPIC = "mr-epic"


def _rebase_path(value: str, moves: dict[Path, Path]) -> str:
    """Move every path-list component of ``value`` under an old root onto its new root."""
    parts = value.split(os.pathsep)
    for index, part in enumerate(parts):
        for old, new in moves.items():
            if part == str(old) or part.startswith(f"{old}/"):
                parts[index] = str(new) + part[len(str(old)) :]
    return os.pathsep.join(parts)


def _enter_live(hive, moves: dict[Path, Path]) -> None:
    """Point the test's environment and its `hive` handle at the live universe."""
    for name, value in list(os.environ.items()):
        moved = _rebase_path(value, moves)
        if moved != value:
            hive.monkeypatch.setenv(name, moved)
    for attr in ("main", "wts", "remote", "cfg_path", "root"):
        setattr(hive, attr, Path(_rebase_path(str(getattr(hive, attr)), moves)))
    config_store.clear_load_cache()


def _from_template(hive, fakebd, steps):
    """Bring the hive to the state after ``steps`` from this worker's templates; return the last
    step's result. ``steps`` is a sequence of ``(label, step)`` with ``step(hive, fakebd)``.

    The snapshot after step *k* is keyed by the pristine universe's digest plus the first *k*
    labels, so a longer chain resumes from a shorter one. Call it only as a test's first action:
    FakeBd must be untouched (enforced) and the universe's files are part of the key, but
    monkeypatches made before the call are not, so a test that patches setup behaviour must run
    its setup for real.
    """
    if vars(fakebd) != vars(FakeBd()):
        raise AssertionError("templated setup needs an untouched FakeBd")
    templates = hive.templates
    bh_home = Path(os.environ["BH_HOME"])
    moves = {hive.root: templates.live / "root", bh_home: templates.live / "bh-home"}
    normalize = {str(old).encode(): f"<{new.name}>".encode() for old, new in moves.items()}
    flavor = (
        tree_digest(hive.root, normalize=normalize),
        tree_digest(bh_home, exclude={"host.yaml"}, normalize=normalize),
    )
    labels = [label for label, _step in steps]
    keys = [(flavor, *labels[: index + 1]) for index in range(len(steps))]
    done = max((index + 1 for index, key in enumerate(keys) if key in templates), default=0)

    if done:
        payload = templates.restore(keys[done - 1])
        _enter_live(hive, moves)
    else:
        live = templates.reset_live()
        copy_tree(hive.root, moves[hive.root])
        copy_tree(bh_home, moves[bh_home])
        _enter_live(hive, moves)
        _git("remote", "set-url", "origin", str(hive.remote), cwd=hive.main)
        stale = {str(old).encode(): b"<stale>" for old in moves}
        assert tree_digest(live, normalize=stale) == tree_digest(live), "unrelocated path"
        payload = {"fakebd": copy.deepcopy(vars(fakebd)), "out": "", "err": "", "result": None}

    for index in range(done, len(steps)):
        vars(fakebd).update(copy.deepcopy(payload["fakebd"]))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = steps[index][1](hive, fakebd)
        payload = {
            "fakebd": copy.deepcopy(vars(fakebd)),
            "out": payload["out"] + out.getvalue(),
            "err": payload["err"] + err.getvalue(),
            "result": result,
        }
        templates.capture(keys[index], payload)
    if done < len(steps):
        payload = templates.restore(keys[-1])  # the building test also runs on a fresh copy

    vars(fakebd).clear()
    vars(fakebd).update(payload["fakebd"])
    sys.stdout.write(payload["out"])
    sys.stderr.write(payload["err"])
    return payload["result"]


def _restored_landed_children(hive, fakebd, epic=_TEMPLATE_EPIC, count=6, dispatcher="disp/lead"):
    """`_start_and_land_children` from this worker's templates, one snapshot per landed child."""
    steps = [
        (("start", epic, dispatcher), lambda h, f: _start_epic(h, f, epic, dispatcher)),
        *[
            (("child", epic, index), lambda h, f, i=index: _land_epic_child(h, f, epic, i))
            for index in range(1, count + 1)
        ],
    ]
    _from_template(hive, fakebd, steps)
    return worktree.locate(config.load(), "myrepo", epic, kind="epic")[2]


def _restored_two_bead_molecule(hive, fakebd, epic="mr-1"):
    """`_land_two_bead_molecule` from this worker's templates."""
    _from_template(
        hive,
        fakebd,
        [(("two-bead", epic), lambda h, f: _land_two_bead_molecule(h, f, epic))],
    )


def test_the_template_fixture_git_env_disables_auto_maintenance(hive):
    """Both the stripped env and the built template repo see maintenance off (bh-i2olnd)."""
    for key, value in QUIET_GIT_SETTINGS.items():
        assert _cfg_get(hive.main, key) == value


def test_tree_template_restores_a_byte_identical_tree_with_working_git_paths(tmp_path):
    """A restore replaces whatever the previous test left with the captured bytes, and the
    absolute paths Git recorded for a linked worktree still resolve on the fixed live root."""
    templates = TreeTemplates(tmp_path / "templates")
    live = templates.reset_live()
    repo, linked = live / "repo", live / "linked"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "human@example.com", cwd=repo)
    _git("config", "user.name", "human", cwd=repo)
    _commit(repo, "chore: init")
    _git("worktree", "add", "-q", "-b", "side", str(linked), cwd=repo)
    captured = tree_digest(live)
    templates.capture("repo", {"beads": ["mr-1"]})

    _commit(linked, "feat: a later test's write", fname="later.txt")
    (live / "stray.txt").write_text("left behind")
    payload = templates.restore("repo")

    assert tree_digest(live) == captured
    assert not (live / "stray.txt").exists()
    assert _git("log", "-1", "--format=%s", "side", cwd=repo).stdout.strip() == "chore: init"
    assert str(linked) in _git("worktree", "list", "--porcelain", cwd=repo).stdout
    assert _git("status", "--porcelain", cwd=linked).stdout == ""
    payload["beads"].append("mr-2")  # a test's payload is its own copy
    assert templates.restore("repo") == {"beads": ["mr-1"]}


def test_tree_template_refuses_a_snapshot_a_test_wrote_into(tmp_path):
    """Writing into a snapshot instead of the live root fails the next restore, so the write
    cannot leak into every later test that restores the same template."""
    from harness.tree_templates import SnapshotMutated

    templates = TreeTemplates(tmp_path / "templates")
    (templates.reset_live() / "README").write_text("template\n")
    templates.capture("readme")
    (templates.root / "snapshot-0" / "README").write_text("mutated\n")

    with pytest.raises(SnapshotMutated, match="changed after capture"):
        templates.restore("readme")


def test_templated_setup_refuses_a_fakebd_the_test_already_used(hive, fakebd):
    """Template keys cover the universe's files, not FakeBd; a used FakeBd must build for real."""
    fakebd.seed("mr-1", title="seeded before setup")

    with pytest.raises(AssertionError, match="untouched FakeBd"):
        _restored_two_bead_molecule(hive, fakebd)


def _open_epic_with_refresh(hive, fakebd, epic):
    _restored_landed_children(hive, fakebd, epic, count=1)
    _commit(hive.main, "fix: integration advanced", fname="main-advance.txt")
    child = f"{epic}.2"
    fakebd.seed(child, title="child 2", parent=epic)
    work.claim(bead=child, as_="dev/child", hive="myrepo")
    branch = f"wt/bead/epic/{epic}"
    refresh = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    return branch, refresh, child, _wt(hive, epic)


def _malformed_container_refresh(hive, branch, refresh, malformation):
    tree = _git("rev-parse", f"{refresh}^{{tree}}", cwd=hive.main).stdout.strip()
    old_container, upstream = _git(
        "show", "-s", "--format=%P", refresh, cwd=hive.main
    ).stdout.split()
    subject = f"chore(merge): refresh {branch} from main"
    if malformation == "invalid-subject":
        args = [
            "commit-tree",
            tree,
            "-p",
            old_container,
            "-p",
            upstream,
            "-m",
            "chore(merge): refresh",
        ]
    elif malformation == "wrong-container":
        args = [
            "commit-tree",
            tree,
            "-p",
            old_container,
            "-p",
            upstream,
            "-m",
            "chore(merge): refresh wt/bead/epic/other from main",
        ]
    elif malformation == "wrong-upstream":
        args = [
            "commit-tree",
            tree,
            "-p",
            old_container,
            "-p",
            upstream,
            "-m",
            f"chore(merge): refresh {branch} from release",
        ]
    elif malformation == "parent-count":
        args = ["commit-tree", tree, "-p", old_container, "-m", subject]
    elif malformation == "reversed":
        args = ["commit-tree", tree, "-p", upstream, "-p", old_container, "-m", subject]
    else:
        disconnected = _git(
            "commit-tree", tree, "-m", "chore: disconnected upstream", cwd=hive.main
        ).stdout.strip()
        args = ["commit-tree", tree, "-p", old_container, "-p", disconnected, "-m", subject]
    return _git(*args, cwd=hive.main).stdout.strip()


def _wrap_reviewed_epic_over_advanced_root(
    hive,
    fakebd,
    *,
    epic="mr-composed",
    count=2,
    subject="",
    reverse_parents=False,
    direct_noise=False,
):
    """Build the real recovery shape: reviewed epic side plus a separately advanced root.

    The accepted form checks out the root first and merges the reviewed epic as parent two.  The
    reverse form preserves the historical bad wrapper as an explicit malformed control.
    """
    seat = _restored_landed_children(hive, fakebd, epic=epic, count=count)
    branch = f"wt/bead/epic/{epic}"
    if direct_noise:
        _commit(seat, "chore: unreviewed epic noise", fname="noise.txt")
    reviewed_tip = _git("rev-parse", branch, cwd=hive.main).stdout.strip()

    root = "mr-root"
    fakebd.seed(root, title="workstream", issue_type="epic")
    _mol_branch(hive, root, extra_subject="feat: advance protected root")
    root_branch = f"wt/bead/epic/{root}"
    fakebd.beads[epic]["parent"] = root

    if reverse_parents:
        message = subject or f"chore(merge): compose {root} into {epic}"
        _git("merge", "--no-ff", root_branch, "-m", message, cwd=seat)
    else:
        message = subject or f"chore(merge): compose {epic} onto {root}"
        _git("checkout", "-q", "--detach", reviewed_tip, cwd=seat)
        _git("branch", "-f", branch, root_branch, cwd=hive.main)
        _git("checkout", "-q", branch, cwd=seat)
        _git("merge", "--no-ff", reviewed_tip, "-m", message, cwd=seat)
    return seat


def _land_reviewed_suffix_children(hive, fakebd, *, epic: str, start: int, count: int = 2):
    """Append ordinary reviewed child bubbles after an existing composition wrapper."""
    for index in range(start, start + count):
        child = f"{epic}.{index}"
        fakebd.seed(child, title=f"suffix child {index}", parent=epic)
        work.claim(bead=child, as_="dev/suffix", hive="myrepo")
        _commit(_wt_of(hive, child), f"feat: {child}", fname=f"suffix-{index}.txt")
        work.submit(bead=child, as_="dev/suffix", hive="myrepo")
        fakebd.resolve_review(child)
        work.merge(bead=child, hive="myrepo", rm=False, molecule=False)


def _append_reviewed_suffix_behind_unsafe_wrapper(
    hive, fakebd, capsys, *, epic: str, start: int, count: int = 2
):
    """Construct reviewed child bubbles after proving dispatch rejects the unsafe wrapper.

    Real dispatch must stop at the new refresh guard. These history-audit tests need the
    impossible suffix topology to check diagnostics for a malformed wrapper buried below
    otherwise attributable child integrations, so only the fixture appends it with Git.
    """
    branch = f"wt/bead/epic/{epic}"
    seat = worktree.locate(config.load(), "myrepo", epic, kind="epic")[2]
    first = f"{epic}.{start}"
    fakebd.seed(first, title=f"suffix child {start}", parent=epic)
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        work.claim(bead=first, as_="dev/suffix", hive="myrepo")
    assert "unsafe container refresh" in capsys.readouterr().err

    for index in range(start, start + count):
        child = f"{epic}.{index}"
        if child != first:
            fakebd.seed(child, title=f"suffix child {index}", parent=epic)
        side = hive.wts / f"synthetic-{child}"
        _git("worktree", "add", "--detach", str(side), branch, cwd=hive.main)
        _commit(side, f"feat: {child}", fname=f"suffix-{index}.txt")
        commit = _git("rev-parse", "HEAD", cwd=side).stdout.strip()
        _git("merge", "--no-ff", commit, "-m", f"chore(merge): bead {child}", cwd=seat)
        bubble = _git("rev-parse", "HEAD", cwd=seat).stdout.strip()
        fakebd.beads[child].update(
            status="closed",
            close_reason="merged",
            metadata={"git.commits": json.dumps([commit, bubble])},
        )
        fakebd.states[child] = {"review": "approved"}


def test_epic_finish_accepts_proven_container_refresh_topology(hive, fakebd, capsys):
    """A normal lifecycle refresh crosses the moving merge-base without becoming child work."""
    epic = _TEMPLATE_EPIC
    branch, refresh, child, _seat = _open_epic_with_refresh(hive, fakebd, epic)
    assert _git("log", "-1", "--format=%s", refresh, cwd=hive.main).stdout.strip() == (
        f"chore(merge): refresh {branch} from main"
    )
    assert _git("show", "-s", "--format=%P", refresh, cwd=hive.main).stdout.split()[1] == (
        _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    )
    _commit(_wt_of(hive, child), f"feat: {child}", fname="child-2.txt")
    work.submit(bead=child, as_="dev/child", hive="myrepo")
    fakebd.resolve_review(child)
    work.merge(bead=child, hive="myrepo", rm=False, molecule=False)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert policy["valid"], policy["errors"]
    assert policy["direct_children"] == policy["integrated_children"] == 2
    assert policy["effective_max_commits"] == 5
    assert "linked/topology" in policy["basis"]

    work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(epic)
    work.finish(epic=epic, hive="myrepo")

    assert fakebd.beads[epic]["status"] == "closed"


def test_claim_rejects_noncanonical_container_refresh_before_dispatch(hive, fakebd, capsys):
    """A hand-made refresh is caught at the next child dispatch, not only at epic finish."""
    epic = "mr-manual-refresh"
    fakebd.seed(epic, title="epic", issue_type="epic")
    fakebd.states[epic] = {"kickoff": "approved"}
    work.start(epic=epic, as_="disp/lead", hive="myrepo")

    seat = _wt(hive, epic)
    _commit(seat, "feat(mol): container-only work", fname="container-only.txt")
    _commit(hive.main, "fix(up): upstream advance", fname="upstream-advance.txt")
    _git(
        "merge",
        "--no-ff",
        "main",
        "-m",
        f"chore(merge): refresh {epic} container from main (829425d9)",
        cwd=seat,
    )

    child = f"{epic}.1"
    fakebd.seed(child, title="first child", parent=epic)
    with pytest.raises(typer.Exit):
        work.claim(bead=child, as_="dev/child", hive="myrepo")

    err = capsys.readouterr().err
    assert "unsafe container refresh" in err
    assert "do not merge upstream into the container by hand" in err
    assert not _wt(hive, child).exists()


def _add_noncanonical_refresh_after_dispatch(hive, epic):
    """Advance main and hand-merge it into an already-open container with the field-bug subject."""
    seat = _wt(hive, epic)
    _commit(hive.main, "fix(up): upstream advance", fname=f"{epic}-upstream.txt")
    _git(
        "merge",
        "--no-ff",
        "main",
        "-m",
        f"chore(merge): refresh {epic} container from main (829425d9)",
        cwd=seat,
    )


def test_merge_rejects_noncanonical_container_refresh_after_child_dispatch(hive, fakebd, capsys):
    """An already-approved child cannot land after a manual refresh corrupts its container."""
    epic, child = "mr-late-refresh", "mr-late-refresh.1"
    fakebd.seed(epic, title="epic", issue_type="epic")
    fakebd.states[epic] = {"kickoff": "approved"}
    work.start(epic=epic, as_="disp/lead", hive="myrepo")
    _commit(_wt(hive, epic), "chore(mol): establish container", fname="container.txt")

    fakebd.seed(child, title="child", parent=epic)
    work.claim(bead=child, as_="dev/child", hive="myrepo")
    _commit(_wt_of(hive, child), "fix(child): approved work", fname="child.txt")
    work.submit(bead=child, as_="dev/child", hive="myrepo")
    fakebd.resolve_review(child)
    _add_noncanonical_refresh_after_dispatch(hive, epic)

    capsys.readouterr()
    with pytest.raises(typer.Exit):
        work.merge(bead=child, hive="myrepo", rm=False, molecule=False)
    err = capsys.readouterr().err
    assert "unsafe container refresh" in err
    assert f"merge {child} into wt/bead/epic/{epic}" in err
    assert fakebd.beads[child]["status"] != "closed"


@pytest.mark.parametrize(
    ("malformation", "expected"),
    [
        ("invalid-subject", "invalid subject"),
        ("wrong-container", "names container"),
        ("wrong-upstream", "names upstream"),
        ("parent-count", "must have exactly two parents"),
        ("reversed", "prior container as first parent"),
        ("unreachable", "upstream-ancestral second parent"),
    ],
)
def test_epic_history_rejects_malformed_container_refresh(
    hive, fakebd, capsys, malformation, expected
):
    """Every refresh allowance is structural; malformed real-Git bubbles fail directly."""
    epic = _TEMPLATE_EPIC
    branch, refresh, child, seat = _open_epic_with_refresh(hive, fakebd, epic)
    malformed = _malformed_container_refresh(hive, branch, refresh, malformation)
    _git("update-ref", f"refs/heads/{branch}", malformed, cwd=hive.main)
    _git("reset", "--hard", malformed, cwd=seat)
    child_wt = _wt_of(hive, child)
    _git("reset", "--hard", malformed, cwd=child_wt)
    _commit(child_wt, f"feat: {child}", fname="child-2.txt")
    work.submit(bead=child, as_="dev/child", hive="myrepo")
    fakebd.resolve_review(child)

    capsys.readouterr()
    with pytest.raises(typer.Exit):
        work.merge(bead=child, hive="myrepo", rm=False, molecule=False)
    merge_err = capsys.readouterr().err
    assert "unsafe container refresh" in merge_err
    assert expected in merge_err
    assert fakebd.beads[child]["status"] != "closed"

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert any(expected in error for error in policy["errors"])
    assert not any("landed direct child missing" in error for error in policy["errors"])

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    assert not fakebd.did("set-state", epic, "review=pending")


def test_epic_submit_accepts_root_first_wrapper_and_recurses_into_reviewed_topology(
    hive, fakebd, capsys
):
    """A recovery wrapper is infrastructure, not a replacement for child provenance.

    Its first parent is the exact advanced workstream root; its second parent is an independently
    reviewed two-child epic.  The audit must recurse into that reviewed side and account its two
    child bubbles plus the explicit wrapper, while the ordinary configured leaf limit stays ten.
    """
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(hive, fakebd, epic=epic)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    payload = json.loads(capsys.readouterr().out)
    assert payload["max_commits"] == 10
    assert payload["history_policy"] == {
        "kind": "epic-reviewed-topology",
        "configured_max_commits": 10,
        "effective_max_commits": 5,
        "direct_children": 2,
        "integrated_children": 2,
        "basis": "5 linked/topology commit(s) from 2 reviewed direct-child integration(s)",
        "valid": True,
        "errors": [],
    }

    work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    assert fakebd.states[epic]["review"] == "pending"


def test_epic_submit_accepts_oldest_root_first_wrapper_followed_by_reviewed_children(
    hive, fakebd, capsys
):
    """The canonical wrapper stays the oldest boundary after later children land.

    Both the wrapper's reviewed side and the newer outer suffix remain independently
    attributable: four child commits, four child bubbles, and the one wrapper.
    """
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(hive, fakebd, epic=epic)
    _land_reviewed_suffix_children(hive, fakebd, epic=epic, start=3)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert policy == {
        "kind": "epic-reviewed-topology",
        "configured_max_commits": 10,
        "effective_max_commits": 9,
        "direct_children": 4,
        "integrated_children": 4,
        "basis": "9 linked/topology commit(s) from 4 reviewed direct-child integration(s)",
        "valid": True,
        "errors": [],
    }

    work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    assert fakebd.states[epic]["review"] == "pending"


@pytest.mark.parametrize("malformation", ["misplaced", "duplicate", "stacked"])
def test_root_first_wrapper_rejects_noncanonical_outer_placement(
    hive, fakebd, capsys, malformation
):
    epic = _TEMPLATE_EPIC
    seat = _wrap_reviewed_epic_over_advanced_root(hive, fakebd, epic=epic)
    branch = f"wt/bead/epic/{epic}"
    wrapper = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    root_tip = _git("rev-parse", f"{wrapper}^1", cwd=hive.main).stdout.strip()
    reviewed_tip = _git("rev-parse", f"{wrapper}^2", cwd=hive.main).stdout.strip()
    message = f"chore(merge): compose {epic} onto mr-root"

    if malformation == "misplaced":
        _git("reset", "--hard", root_tip, cwd=seat)
        _land_reviewed_suffix_children(hive, fakebd, epic=epic, start=3, count=1)
        _git("merge", "--no-ff", reviewed_tip, "-m", message, cwd=seat)
    elif malformation == "duplicate":
        tree = _git("rev-parse", f"{wrapper}^{{tree}}", cwd=hive.main).stdout.strip()
        duplicate = _git(
            "commit-tree",
            tree,
            "-p",
            wrapper,
            "-p",
            reviewed_tip,
            "-m",
            message,
            cwd=hive.main,
        ).stdout.strip()
        _git("update-ref", f"refs/heads/{branch}", duplicate, cwd=hive.main)
    else:
        nested_base = _git("merge-base", root_tip, reviewed_tip, cwd=hive.main).stdout.strip()
        reviewed_tree = _git("rev-parse", f"{reviewed_tip}^{{tree}}", cwd=hive.main).stdout.strip()
        inner = _git(
            "commit-tree",
            reviewed_tree,
            "-p",
            reviewed_tip,
            "-p",
            nested_base,
            "-m",
            message,
            cwd=hive.main,
        ).stdout.strip()
        root_tree = _git("rev-parse", f"{root_tip}^{{tree}}", cwd=hive.main).stdout.strip()
        outer = _git(
            "commit-tree",
            root_tree,
            "-p",
            root_tip,
            "-p",
            inner,
            "-m",
            message,
            cwd=hive.main,
        ).stdout.strip()
        _git("update-ref", f"refs/heads/{branch}", outer, cwd=hive.main)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert any(
        marker in " ".join(policy["errors"]) for marker in ("oldest", "more than once", "stacked")
    )


@pytest.mark.parametrize("malformation", ["direct-noise", "missing-linkage", "unaccounted-merge"])
def test_root_first_wrapper_rejects_unreviewed_outer_suffix(hive, fakebd, capsys, malformation):
    epic = _TEMPLATE_EPIC
    seat = _wrap_reviewed_epic_over_advanced_root(hive, fakebd, epic=epic)
    branch = f"wt/bead/epic/{epic}"

    if malformation == "direct-noise":
        _commit(seat, "chore: unreviewed suffix noise", fname="suffix-noise.txt")
    elif malformation == "missing-linkage":
        _land_reviewed_suffix_children(hive, fakebd, epic=epic, start=3, count=1)
        fakebd.beads[f"{epic}.3"]["metadata"].pop("git.commits")
    else:
        tip = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
        tree = _git("rev-parse", f"{tip}^{{tree}}", cwd=hive.main).stdout.strip()
        side = _git(
            "commit-tree", tree, "-p", tip, "-m", "feat: unreviewed side", cwd=hive.main
        ).stdout.strip()
        merge = _git(
            "commit-tree",
            tree,
            "-p",
            tip,
            "-p",
            side,
            "-m",
            "chore(merge): bead mr-not-a-child",
            cwd=hive.main,
        ).stdout.strip()
        _git("update-ref", f"refs/heads/{branch}", merge, cwd=hive.main)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert policy["integrated_children"] == 2
    assert any(
        marker in " ".join(policy["errors"])
        for marker in ("unaccounted", "not linked", "non-child")
    )


def test_root_first_wrapper_rejects_duplicate_child_attribution_in_suffix(hive, fakebd, capsys):
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(hive, fakebd, epic=epic)
    branch = f"wt/bead/epic/{epic}"
    tip = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    tree = _git("rev-parse", f"{tip}^{{tree}}", cwd=hive.main).stdout.strip()
    side = _git(
        "commit-tree", tree, "-p", tip, "-m", "feat: duplicate child side", cwd=hive.main
    ).stdout.strip()
    merge = _git(
        "commit-tree",
        tree,
        "-p",
        tip,
        "-p",
        side,
        "-m",
        f"chore(merge): bead {epic}.1",
        cwd=hive.main,
    ).stdout.strip()
    linked = json.loads(fakebd.beads[f"{epic}.1"]["metadata"]["git.commits"])
    fakebd.beads[f"{epic}.1"]["metadata"]["git.commits"] = json.dumps([*linked, side, merge])
    _git("update-ref", f"refs/heads/{branch}", merge, cwd=hive.main)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert any("integrated more than once" in error for error in policy["errors"])


def test_epic_submit_rejects_noncanonical_composition_subject(hive, fakebd, capsys):
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(
        hive,
        fakebd,
        epic=epic,
        subject=f"chore(merge): compose {epic} into mr-root",
    )

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert "unaccounted epic merge" in err
    assert not fakebd.did("set-state", epic, "review=pending")


def test_epic_submit_rejects_wrong_epic_composition_wrapper(hive, fakebd, capsys):
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(
        hive,
        fakebd,
        epic=epic,
        subject="chore(merge): compose mr-other onto mr-root",
    )

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert f"names mr-other, expected current epic {epic}" in err
    assert not fakebd.did("set-state", epic, "review=pending")


def _wrap_reviewed_epic_with_reversed_parents(
    hive,
    fakebd,
    *,
    epic: str,
    composed_epic: str,
    composed_parent: str,
):
    """Build and prove the reviewed-tip-first parent pair for a canonical-looking wrapper."""
    root = "mr-root"
    seat = _restored_landed_children(hive, fakebd, epic=epic, count=2)
    branch = f"wt/bead/epic/{epic}"
    reviewed_tip = _git("rev-parse", branch, cwd=hive.main).stdout.strip()

    fakebd.seed(root, title="workstream", issue_type="epic")
    _mol_branch(hive, root, extra_subject="feat: advance protected root")
    root_branch = f"wt/bead/epic/{root}"
    authoritative_parent_tip = _git("rev-parse", root_branch, cwd=hive.main).stdout.strip()
    fakebd.beads[epic]["parent"] = root

    _git(
        "merge",
        "--no-ff",
        root_branch,
        "-m",
        f"chore(merge): compose {composed_epic} onto {composed_parent}",
        cwd=seat,
    )
    wrapper = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    actual_parents = (
        _git("show", "-s", "--format=%P", wrapper, cwd=hive.main).stdout.strip().split()
    )
    assert actual_parents == [reviewed_tip, authoritative_parent_tip]


def test_epic_submit_rejects_canonical_composition_wrapper_with_reversed_parents(
    hive, fakebd, capsys
):
    """A canonical subject cannot disguise a reviewed-tip-first wrapper."""
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_with_reversed_parents(
        hive,
        fakebd,
        epic=epic,
        composed_epic=epic,
        composed_parent="mr-root",
    )

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert "must use the exact integration base as first parent" in err
    assert not fakebd.did("set-state", epic, "review=pending")


def test_epic_submit_rejects_buried_canonical_reversal_after_reviewed_suffixes(
    hive, fakebd, capsys
):
    """Reviewed provenance remains visible alongside the exact reversed-boundary diagnostic."""
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_with_reversed_parents(
        hive,
        fakebd,
        epic=epic,
        composed_epic=epic,
        composed_parent="mr-root",
    )
    _append_reviewed_suffix_behind_unsafe_wrapper(hive, fakebd, capsys, epic=epic, start=3, count=2)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert policy["effective_max_commits"] == 9
    assert policy["direct_children"] == 4
    assert policy["integrated_children"] == 4
    assert policy["basis"] == (
        "9 linked/topology commit(s) from 4 reviewed direct-child integration(s)"
    )
    assert not policy["valid"]
    assert len(policy["errors"]) == 1
    assert "must use the exact integration base as first parent" in policy["errors"][0]

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert "must use the exact integration base as first parent" in err
    assert not fakebd.did("set-state", epic, "review=pending")


@pytest.mark.parametrize(
    ("epic", "composed_epic", "composed_parent", "identity_diagnostics"),
    [
        (
            "mr-buried-reverse-wrong-epic",
            "mr-other",
            "mr-root",
            ["names mr-other, expected current epic mr-buried-reverse-wrong-epic"],
        ),
        (
            "mr-buried-reverse-wrong-parent",
            "mr-buried-reverse-wrong-parent",
            "mr-other-root",
            ["names parent mr-other-root, expected mr-root"],
        ),
    ],
)
def test_buried_reversed_wrapper_reports_identity_before_parent_order(
    hive,
    fakebd,
    capsys,
    epic,
    composed_epic,
    composed_parent,
    identity_diagnostics,
):
    _wrap_reviewed_epic_with_reversed_parents(
        hive,
        fakebd,
        epic=epic,
        composed_epic=composed_epic,
        composed_parent=composed_parent,
    )
    _append_reviewed_suffix_behind_unsafe_wrapper(hive, fakebd, capsys, epic=epic, start=3, count=2)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert policy["effective_max_commits"] == 9
    assert policy["integrated_children"] == 4
    assert policy["basis"] == (
        "9 linked/topology commit(s) from 4 reviewed direct-child integration(s)"
    )
    assert len(policy["errors"]) == len(identity_diagnostics)
    assert all(
        any(diagnostic in error for error in policy["errors"])
        for diagnostic in identity_diagnostics
    )
    assert not any(
        "must use the exact integration base as first parent" in error for error in policy["errors"]
    )

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert all(diagnostic in err for diagnostic in identity_diagnostics)
    assert "must use the exact integration base as first parent" not in err
    assert not fakebd.did("set-state", epic, "review=pending")


@pytest.mark.parametrize("malformation", ["missing-linkage", "duplicate"])
def test_buried_reversed_wrapper_rejects_invalid_reviewed_suffix(
    hive, fakebd, capsys, malformation
):
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_with_reversed_parents(
        hive,
        fakebd,
        epic=epic,
        composed_epic=epic,
        composed_parent="mr-root",
    )
    _append_reviewed_suffix_behind_unsafe_wrapper(hive, fakebd, capsys, epic=epic, start=3, count=2)

    if malformation == "missing-linkage":
        fakebd.beads[f"{epic}.4"]["metadata"].pop("git.commits")
        expected_marker = "not linked"
        expected_integrated = 3
    else:
        branch = f"wt/bead/epic/{epic}"
        tip = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
        tree = _git("rev-parse", f"{tip}^{{tree}}", cwd=hive.main).stdout.strip()
        side = _git(
            "commit-tree", tree, "-p", tip, "-m", "feat: duplicate suffix", cwd=hive.main
        ).stdout.strip()
        merge = _git(
            "commit-tree",
            tree,
            "-p",
            tip,
            "-p",
            side,
            "-m",
            f"chore(merge): bead {epic}.3",
            cwd=hive.main,
        ).stdout.strip()
        linked = json.loads(fakebd.beads[f"{epic}.3"]["metadata"]["git.commits"])
        fakebd.beads[f"{epic}.3"]["metadata"]["git.commits"] = json.dumps([*linked, side, merge])
        _git("update-ref", f"refs/heads/{branch}", merge, cwd=hive.main)
        expected_marker = "integrated more than once"
        expected_integrated = 4

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]

    assert not policy["valid"]
    assert policy["integrated_children"] == expected_integrated
    assert any(expected_marker in error for error in policy["errors"])


def test_buried_reversed_wrapper_rejects_malformed_parent_count(hive, fakebd, capsys):
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_with_reversed_parents(
        hive,
        fakebd,
        epic=epic,
        composed_epic=epic,
        composed_parent="mr-root",
    )
    seat = worktree.locate(config.load(), "myrepo", epic, kind="epic")[2]
    branch = f"wt/bead/epic/{epic}"
    wrapper = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    tree = _git("rev-parse", f"{wrapper}^{{tree}}", cwd=hive.main).stdout.strip()
    parents = _git("show", "-s", "--format=%P", wrapper, cwd=hive.main).stdout.split()
    third_parent = _git("rev-parse", f"{parents[0]}^1", cwd=hive.main).stdout.strip()
    malformed = _git(
        "commit-tree",
        tree,
        "-p",
        parents[0],
        "-p",
        parents[1],
        "-p",
        third_parent,
        "-m",
        f"chore(merge): compose {epic} onto mr-root",
        cwd=hive.main,
    ).stdout.strip()
    _git("reset", "--hard", malformed, cwd=seat)
    _land_reviewed_suffix_children(hive, fakebd, epic=epic, start=3, count=2)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]

    assert not policy["valid"]
    assert any("must have exactly two parents" in error for error in policy["errors"])


@pytest.mark.parametrize(
    ("composed_epic", "composed_parent", "identity_diagnostics"),
    [
        (
            "mr-other",
            "mr-root",
            ["names mr-other, expected current epic mr-reverse-wrong-identity"],
        ),
        (
            "mr-reverse-wrong-identity",
            "mr-other-root",
            ["names parent mr-other-root, expected mr-root"],
        ),
        (
            "mr-other",
            "mr-other-root",
            [
                "names mr-other, expected current epic mr-reverse-wrong-identity",
                "names parent mr-other-root, expected mr-root",
            ],
        ),
    ],
)
def test_reversed_composition_wrapper_reports_identity_before_parent_order(
    hive,
    fakebd,
    capsys,
    composed_epic,
    composed_parent,
    identity_diagnostics,
):
    epic = "mr-reverse-wrong-identity"
    _wrap_reviewed_epic_with_reversed_parents(
        hive,
        fakebd,
        epic=epic,
        composed_epic=composed_epic,
        composed_parent=composed_parent,
    )

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert all(diagnostic in err for diagnostic in identity_diagnostics)
    assert "must use the exact integration base as first parent" not in err
    assert not fakebd.did("set-state", epic, "review=pending")


def test_root_first_wrapper_rejects_wrong_authoritative_parent_identity(hive, fakebd, capsys):
    """The epic token cannot make a wrapper for a different bd parent trustworthy."""
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(
        hive,
        fakebd,
        epic=epic,
        subject=f"chore(merge): compose {epic} onto mr-other-root",
    )

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert "names parent mr-other-root, expected mr-root" in err
    assert not fakebd.did("set-state", epic, "review=pending")


@pytest.mark.parametrize("malformation", ["direct-noise", "missing-linkage"])
def test_root_first_wrapper_never_hides_unaccounted_review_history(
    hive, fakebd, capsys, malformation
):
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(
        hive,
        fakebd,
        epic=epic,
        direct_noise=malformation == "direct-noise",
    )
    if malformation == "missing-linkage":
        fakebd.beads[f"{epic}.1"]["metadata"].pop("git.commits")

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert "unaccounted" in err or "linked" in err
    assert not fakebd.did("set-state", epic, "review=pending")


def test_root_first_wrapper_rejects_an_empty_reviewed_side(hive, fakebd, capsys):
    """A canonical wrapper cannot itself stand in for reviewed epic history.

    Build the exact adversarial graph with real Git plumbing: A is the original epic base, the
    protected root advances to R, and wrapper W names parents [R, A].  Since parent two is already
    an ancestor of parent one, the reviewed side contributes no commit or child integration.
    """
    epic = "mr-empty-compose"
    root = "mr-root"
    base_sha = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    fakebd.seed(root, title="workstream", issue_type="epic")
    _mol_branch(hive, root, extra_subject="feat: advance protected root")
    root_branch = f"wt/bead/epic/{root}"
    root_sha = _git("rev-parse", root_branch, cwd=hive.main).stdout.strip()
    root_tree = _git("rev-parse", f"{root_sha}^{{tree}}", cwd=hive.main).stdout.strip()
    fakebd.seed(epic, title="empty composed epic", issue_type="epic", parent=root)

    wrapper = _git(
        "commit-tree",
        root_tree,
        "-p",
        root_sha,
        "-p",
        base_sha,
        "-m",
        f"chore(merge): compose {epic} onto {root}",
        cwd=hive.main,
    ).stdout.strip()
    _git("update-ref", f"refs/heads/wt/bead/epic/{epic}", wrapper, cwd=hive.main)

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert policy["integrated_children"] == 0
    assert any("empty reviewed side" in error for error in policy["errors"])


def test_root_first_wrapper_requires_a_proven_landed_child_integration(hive, fakebd, capsys):
    """A non-empty second-parent range made only of direct noise is not reviewed topology."""
    epic = _TEMPLATE_EPIC
    _wrap_reviewed_epic_over_advanced_root(
        hive,
        fakebd,
        epic=epic,
        count=0,
        direct_noise=True,
    )

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert policy["integrated_children"] == 0
    assert any("no proven landed direct-child integration" in error for error in policy["errors"])


def test_rebased_child_records_final_provenance_for_epic_submit_and_finish(
    hive, fakebd, monkeypatch, capsys
):
    """A reviewed child may be replayed onto a newer container tip during serialized merge.
    Record the rewritten child commit as durable provenance so the assembled epic audit accepts
    both direct-child bubbles rather than falsely classifying routine rebase recovery as noise."""
    epic = "mr-rebased-child"
    fakebd.seed(epic, title="epic", issue_type="epic")
    fakebd.states[epic] = {"kickoff": "approved"}
    work.start(epic=epic, as_="disp/lead", hive="myrepo")
    children = [f"{epic}.1", f"{epic}.2"]
    for index, child in enumerate(children, 1):
        fakebd.seed(child, title=child, parent=epic)
        work.claim(bead=child, as_="dev/child", hive="myrepo")
        _commit(_wt_of(hive, child), f"feat: {child}", fname=f"child-{index}.txt")
        work.submit(bead=child, as_="dev/child", hive="myrepo")
        fakebd.resolve_review(child)

    work.merge(bead=children[0], hive="myrepo", rm=False, molecule=False)
    second_branch = f"wt/bead/issue/{children[1]}"
    submitted_sha = _git("rev-parse", second_branch, cwd=hive.main).stdout.strip()
    real_merge_no_ff = worktree_merge.merge_no_ff
    calls = 0

    def conflict_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return 1, "forced stale-base conflict"
        return real_merge_no_ff(*args, **kwargs)

    monkeypatch.setattr(worktree_merge, "merge_no_ff", conflict_once)
    work.merge(bead=children[1], hive="myrepo", rm=False, molecule=False)

    rebased_sha = _git("rev-parse", second_branch, cwd=hive.main).stdout.strip()
    assert rebased_sha != submitted_sha
    assert rebased_sha in git_linkage.read_commits(children[1], hive.main)
    assert "rebased onto a newer base first" in capsys.readouterr().out

    work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(epic)
    work.finish(epic=epic, hive="myrepo")

    assert fakebd.beads[epic]["status"] == "closed"
    assert _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == (
        f"chore(merge): molecule {epic}"
    )


def test_zero_delta_rebase_bounces_without_closing_or_linking_child(
    hive, fakebd, capsys, monkeypatch
):
    """If replay drops every reviewed patch as already present, no child commit remains to
    introduce through a no-ff bubble. Fail closed and restore the submitted branch instead of
    closing the child against another child's existing integration tip. The A→B→C versus A→B
    history exercises Git's real merge conflict, abort, previously-applied skip, and restoration
    paths without mocking a merge result."""
    epic = "mr-zero-delta-child"
    (hive.main / "same.txt").write_text("A\n")
    _git("add", "same.txt", cwd=hive.main)
    _git("commit", "-qm", "chore: seed shared state A", cwd=hive.main)
    fakebd.seed(epic, title="epic", issue_type="epic")
    fakebd.states[epic] = {"kickoff": "approved"}
    work.start(epic=epic, as_="disp/lead", hive="myrepo")
    children = [f"{epic}.1", f"{epic}.2"]
    for index, child in enumerate(children, 1):
        fakebd.seed(child, title=child, parent=epic)
        work.claim(bead=child, as_="dev/child", hive="myrepo")
        child_wt = _wt_of(hive, child)
        (child_wt / "same.txt").write_text("B\n")
        _git("add", "same.txt", cwd=child_wt)
        monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-09-08T12:00:00+00:00")
        monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-09-08T12:00:00+00:00")
        # Distinct messages keep the two identical patches as distinct reviewed commits even
        # when Git gives both commits the same one-second timestamp under xdist. Fixed dates make
        # the adversarial graph deterministic while still proving the commits remain distinct.
        _git("commit", "-qm", f"feat: child {index} advances shared state to B", cwd=child_wt)
        monkeypatch.delenv("GIT_AUTHOR_DATE")
        monkeypatch.delenv("GIT_COMMITTER_DATE")
        if index == 1:
            (child_wt / "same.txt").write_text("C\n")
            _git("add", "same.txt", cwd=child_wt)
            _git("commit", "-qm", "feat: advance first child to C", cwd=child_wt)
        work.submit(bead=child, as_="dev/child", hive="myrepo")
        fakebd.resolve_review(child)

    work.merge(bead=children[0], hive="myrepo", rm=False, molecule=False)
    branch = f"wt/bead/issue/{children[1]}"
    base = f"wt/bead/epic/{epic}"
    branch_before = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    base_before = _git("rev-parse", base, cwd=hive.main).stdout.strip()
    linkage_before = git_linkage.read_commits(children[1], hive.main)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead=children[1], hive="myrepo", rm=False, molecule=False)

    assert _git("rev-parse", base, cwd=hive.main).stdout.strip() == base_before
    assert _git("rev-parse", branch, cwd=hive.main).stdout.strip() == branch_before
    assert git_linkage.read_commits(children[1], hive.main) == linkage_before
    assert fakebd.beads[children[1]]["status"] != "closed"
    assert fakebd.states[children[1]]["review"] == "changes-requested"
    assert "zero-delta" in capsys.readouterr().err


def test_epic_submit_and_finish_accept_reviewed_topology_over_leaf_limit(hive, fakebd, capsys):
    """Six one-commit children produce twelve commits over base. The ordinary leaf maximum is
    still ten, but every commit is accounted for by a reviewed child plus its no-ff bubble, so
    epic submit and the merge-time preflight both accept the graph without rewriting it."""
    epic = _TEMPLATE_EPIC
    _restored_landed_children(hive, fakebd, epic, count=6)
    branch = f"wt/bead/epic/{epic}"
    assert worktree.history(registry.resolve_hive(config.load(), "myrepo"), branch, "main")[0] == 12

    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    payload = json.loads(capsys.readouterr().out)
    assert payload["max_commits"] == 10  # configured leaf limit remains unchanged
    assert payload["history_policy"] == {
        "kind": "epic-reviewed-topology",
        "configured_max_commits": 10,
        "effective_max_commits": 12,
        "direct_children": 6,
        "integrated_children": 6,
        "basis": "12 linked commit(s) from 6 reviewed direct-child integration(s)",
        "valid": True,
        "errors": [],
    }

    work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    work.review(bead=epic, run_validate=False, demo=False, view=["log"], hive="myrepo")
    assert "epic-reviewed-topology" in capsys.readouterr().out
    fakebd.resolve_review(epic)
    work.finish(epic=epic, hive="myrepo")

    assert fakebd.beads[epic]["status"] == "closed"
    assert _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == (
        f"chore(merge): molecule {epic}"
    )


def test_epic_submit_rejects_unaccounted_direct_commit(hive, fakebd, capsys):
    """A conventional-looking checkpoint committed directly on the epic spine is not child
    provenance. A larger numeric allowance must never turn that noise into accepted history."""
    epic = _TEMPLATE_EPIC
    seat = _restored_landed_children(hive, fakebd, epic, count=1)
    _commit(seat, "chore: direct epic checkpoint", fname="direct.txt")

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert "unaccounted" in err and "direct epic checkpoint" in err
    assert not fakebd.did("set-state", epic, "review=pending")


def test_epic_finish_rechecks_and_rejects_missing_child_linkage(hive, fakebd, capsys):
    """Finish independently re-runs the topology guard. Removing the durable linkage from an
    otherwise plausible child bubble makes the range unverifiable and leaves main untouched."""
    epic = _TEMPLATE_EPIC
    _restored_landed_children(hive, fakebd, epic, count=1)
    fakebd.beads[f"{epic}.1"]["metadata"].pop("git.commits")
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.finish(
            epic=epic,
            hive="myrepo",
            override_validation="gate infrastructure is broken",
            override_as="Alice Operator",
        )

    err = capsys.readouterr().err
    assert "linked" in err and f"{epic}.1" in err
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before
    assert fakebd.beads[epic]["status"] != "closed"


def test_finish_one_shot_override_cannot_bypass_clean_target_guard(hive, fakebd):
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    dirty = hive.main / "README.md"
    dirty.write_text(dirty.read_text() + "\nuncommitted\n")
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.finish(
            epic="mr-1",
            hive="myrepo",
            override_validation="gate infrastructure is broken",
            override_as="Alice Operator",
        )

    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before
    root = validation_records._validation_root(hive.main)
    assert not (root / "bypasses").exists()


def test_finish_lands_reviewed_molecule_with_unattended_orca_scratch(hive, fakebd):
    epic = _TEMPLATE_EPIC
    _restored_landed_children(hive, fakebd, epic=epic, count=1)
    work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(epic)
    screenshot = hive.main / ".orca" / "drops" / "Screenshot 2026-08-10.png"
    screenshot.parent.mkdir(parents=True)
    screenshot.write_bytes(b"operator screenshot")
    assert _git("diff", "--stat", cwd=hive.main).stdout == ""

    work.finish(epic=epic, hive="myrepo")

    assert fakebd.beads[epic]["status"] == "closed"
    assert screenshot.read_bytes() == b"operator screenshot"
    assert _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == (
        f"chore(merge): molecule {epic}"
    )


def test_finish_refuses_colliding_untracked_file_without_bouncing_review(hive, fakebd, capsys):
    epic = _TEMPLATE_EPIC
    _restored_landed_children(hive, fakebd, epic=epic, count=1)
    work.submit(bead=epic, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(epic)
    review_before = fakebd.states[epic]["review"]
    operator_file = hive.main / "child-1.txt"
    operator_file.write_text("operator data")
    before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.finish(epic=epic, hive="myrepo")

    err = capsys.readouterr().err
    assert "untracked path collides" in err and operator_file.name in err
    assert operator_file.read_text() == "operator data"
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == before
    assert fakebd.states[epic]["review"] == review_before


def test_epic_submit_rejects_landed_direct_child_without_integration(hive, fakebd, capsys):
    """A child disposition alone is not reviewed topology. Every landed direct work child must
    be attributable to exactly one lifecycle bubble in the assembled epic range."""
    epic = _TEMPLATE_EPIC
    _restored_landed_children(hive, fakebd, epic, count=1)
    missing = f"{epic}.2"
    fakebd.seed(
        missing,
        title="landed without a bubble",
        parent=epic,
        status="closed",
        close_reason="merged",
    )

    with pytest.raises(typer.Exit):
        work.submit(bead=epic, as_="disp/lead", hive="myrepo")

    err = capsys.readouterr().err
    assert "landed direct child" in err and missing in err
    assert not fakebd.did("set-state", epic, "review=pending")


def test_merge_molecule_closes_swarm_bead(hive, fakebd):
    """Landing a molecule closes the swarm orchestration bead created at kickoff (bh-7tno) —
    otherwise every landed molecule leaves one permanent open type:molecule bead behind. A
    swarm over a DIFFERENT epic stays untouched."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.seed("mr-swarm", title="Swarm: mr-1", issue_type="molecule")
    fakebd.swarms = [
        {"id": "mr-swarm", "epic_id": "mr-1", "status": "active"},
        {"id": "mr-other", "epic_id": "mr-99", "status": "active"},
    ]

    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    assert fakebd.beads["mr-swarm"]["status"] == "closed"
    assert fakebd.beads["mr-swarm"]["close_reason"] == "molecule mr-1 landed"
    assert "mr-other" not in fakebd.beads or fakebd.beads["mr-other"].get("status") != "closed"


def test_merge_molecule_lands_as_one_bubble(hive, fakebd):
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    # ONE --no-ff bubble on main: subject "chore(merge): molecule <epic>", merge + two parents
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=hive.main).stdout.strip() == "main"
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-1"
    )
    parents = _git("rev-list", "--parents", "-n", "1", "HEAD", cwd=hive.main).stdout.split()
    assert len(parents) == 3
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() != main_before  # main advanced
    # the per-bead merges live INSIDE the bubble (reachable from main now)
    subjects = _git("log", "--format=%s", "main", cwd=hive.main).stdout.split("\n")
    assert "chore(merge): bead mr-1.1" in subjects and "chore(merge): bead mr-1.2" in subjects
    # epic closed (reason recorded), molecule branch deleted, slot released
    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert fakebd.did("close", "mr-1", "--reason", "molecule landed")
    assert not worktree._branch_exists(hive.main, "wt/bead/epic/mr-1")
    assert fakebd.did("merge-slot", "acquire") and fakebd.did("merge-slot", "release")


def test_merge_molecule_conflict_bounces_epic_with_recorded_conflict_map(hive, fakebd):
    """bh-2p6w: a genuine molecule-land conflict (two epics landing divergent edits to the same
    line — the reported bh-baml-dxo/bh-baml-8u9 shape). The merger cannot hand-resolve it, so
    `merge --molecule` must abort cleanly (main untouched, nothing landed) AND escalate as
    RECORDED, ROUTABLE bd state on the epic — a note naming the conflicted path plus a bounce to
    review=changes-requested — rather than only a printed transcript."""
    _commit(hive.main, "base\n", fname="shared.txt")
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1", title="epic")
    fakebd.seed("mr-1.1", title="t", parent="mr-1")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _set_line(_wt_of(hive, "mr-1.1"), "X\n")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    _mol_branch(hive, "mr-2")  # forks off main BEFORE mr-1 lands — the parallel-epic conflict shape
    fakebd.seed("mr-2", title="epic")
    fakebd.seed("mr-2.1", title="t", parent="mr-2")
    work.claim(bead="mr-2.1", as_="", hive="myrepo")
    _set_line(_wt_of(hive, "mr-2.1"), "Y\n")
    work.submit(bead="mr-2.1", hive="myrepo")
    fakebd.approve("mr-2.1")
    work.merge(bead="mr-2.1", hive="myrepo", rm=False, molecule=False)

    work.merge(bead="mr-1", hive="myrepo", molecule=True)  # lands clean → main has X
    main_tip = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-2", hive="myrepo", molecule=True)

    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_tip  # nothing landed
    assert fakebd.beads["mr-2"]["status"] != "closed"
    assert fakebd.states["mr-2"]["review"] == "changes-requested"
    note_calls = [args for _actor, args in fakebd.calls if args[:2] == ["note", "mr-2"]]
    assert note_calls and "shared.txt" in " ".join(note_calls[0])
    assert fakebd.did("merge-slot", "release")  # slot freed even on the failing path


# ---- work.landing: pr (PR-only-main repos, bh-v0wu) --------------------------
#
# Landing onto the SHARED integration branch with `work.landing: pr` publishes a PR instead of
# local-merging: push the branch (work.push_remote), `gh pr create`, open a `gh:pr` gate, record
# `landing=pr-pending` — the bead/epic stays OPEN and main never moves. All gh goes through the
# ghpr.run seam (FakeGh); landing=local behavior is byte-identical to before (regression below).


def test_merge_pr_landing_pushes_creates_pr_gate_and_leaves_open(hive, fakebd, fakegh):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    fakebd.seed("mr-20", title="add the widget", acceptance_criteria="widget visible")
    _take_to_approved(hive, fakebd, "mr-20")
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    work.merge(bead="mr-20", hive="myrepo", rm=False, molecule=False)

    # pushed for the PR; PR opened against the integration branch with the bead digest
    assert _remote_has(hive, "wt/bead/issue/mr-20")
    (create,) = fakegh.created()
    assert create[create.index("--base") + 1] == "main"
    assert create[create.index("--head") + 1] == "wt/bead/issue/mr-20"
    assert create[create.index("--title") + 1] == "add the widget"
    body = create[create.index("--body") + 1]
    assert "mr-20" in body and "widget visible" in body  # id + acceptance in the body
    # gh:pr gate blocks the bead; PR recorded; bead OPEN in pr-pending; main unmoved
    assert any(
        g["await_type"] == "gh:pr" and g["status"] == "open" and "pr-merge" in g["description"]
        for g in fakebd.gates
    )
    assert fakebd.states["mr-20"]["landing"] == "pr-pending"
    assert fakebd.did("set-state", "mr-20", "landing=pr-pending")
    # …and the gate waits on THIS PR, so bd's gh:pr checker can resolve it (bh-srb1r)
    assert fakebd.did("gate", "create", "--blocks", "mr-20", "--await-id", "7")
    assert fakebd.beads["mr-20"]["status"] != "closed"
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before


def test_merge_pr_landing_rerun_reuses_open_pr_and_gate(hive, fakebd, fakegh):
    """Re-running the pr landing is idempotent: the open PR and its gh:pr gate are reused —
    no duplicate PR, no duplicate gate, and the landing's own gate does not block the re-run."""
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    fakebd.seed("mr-21", title="t")
    _take_to_approved(hive, fakebd, "mr-21")
    work.merge(bead="mr-21", hive="myrepo", rm=False, molecule=False)
    # GitHub now reports the PR open
    fakegh.prs = [{"number": 7, "url": fakegh.create_url, "state": "OPEN", "mergedAt": None}]

    work.merge(bead="mr-21", hive="myrepo", rm=False, molecule=False)

    assert len(fakegh.created()) == 1  # no second PR
    assert sum(1 for g in fakebd.gates if g["await_type"] == "gh:pr" and g["status"] == "open") == 1


def test_merge_pr_landing_bead_into_molecule_stays_local(hive, fakebd, fakegh):
    """Only the SHARED-branch boundary is PR-governed: a bead landing into its molecule
    container still merges locally --no-ff even under landing: pr."""
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")

    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    mol = "wt/bead/epic/mr-1"
    assert _git("log", "-1", "--format=%s", mol, cwd=hive.main).stdout.strip() == (
        "chore(merge): bead mr-1.1"
    )
    assert fakebd.beads["mr-1.1"]["status"] == "closed"  # local land closes as before
    assert fakegh.created() == []  # no PR at the molecule boundary


def test_finish_pr_landing_opens_pr_for_molecule_and_leaves_epic_open(hive, fakebd, fakegh):
    """finish <epic> under landing: pr validates the assembled molecule, then publishes it as a
    PR: container pushed, PR opened, gh:pr gate + pr-pending recorded, epic OPEN, container
    branch preserved (the PR needs it), main unmoved."""
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"  # finish guards epic-ness
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    work.finish(epic="mr-1", hive="myrepo")

    assert _remote_has(hive, "wt/bead/epic/mr-1")
    (create,) = fakegh.created()
    assert create[create.index("--head") + 1] == "wt/bead/epic/mr-1"
    assert create[create.index("--base") + 1] == "main"
    assert fakebd.states["mr-1"]["landing"] == "pr-pending"
    assert fakebd.beads["mr-1"]["status"] != "closed"
    assert worktree._branch_exists(hive.main, "wt/bead/epic/mr-1")  # kept for the PR
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before


def test_merge_local_landing_never_touches_gh(hive, fakebd, monkeypatch):
    """Regression: with landing unset (local, the default) the merge path never invokes gh —
    byte-identical behavior to before the pr mode existed."""

    def _boom(*_a, **_k):
        raise AssertionError("gh invoked on a landing=local merge")

    monkeypatch.setattr(ghpr, "run", _boom)
    fakebd.seed("mr-22", title="t")
    _take_to_approved(hive, fakebd, "mr-22")

    work.merge(bead="mr-22", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["mr-22"]["status"] == "closed"
    assert fakebd.beads["mr-22"]["close_reason"] == "merged"


def test_submit_pushes_to_configured_remote(hive, fakebd, fakegh, monkeypatch):
    """work.push_remote is honored at submit's out-of-process publish (the old origin hardcode)."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'review_gate: "human"', 'review_gate: "gh:pr"\n  push_remote: "upstream"'
        )
    )
    pushes = []
    monkeypatch.setattr(
        worktree, "push_branch", lambda entry, branch, remote="origin": pushes.append(remote) or 0
    )
    fakebd.seed("mr-23", title="t")
    work.claim(bead="mr-23", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-23"), "feat: x")

    work.submit(bead="mr-23", hive="myrepo")

    assert pushes == ["upstream"]


# ---- kind=external submit: fork push target (bh-uxam.2) --------------------


def test_submit_external_hive_pushes_to_fork_even_under_a_human_gate(hive, fakebd, monkeypatch):
    """A contribution (kind=external) hive pushes its branch to the fork on EVERY submit — not
    just an out-of-process `gh:` gate — because the branch has to exist on the fork before a
    future PR (bh-uxam.6) can ever target upstream."""
    hive.cfg_path.write_text(CONFIG_YAML_EXTERNAL)  # review_gate stays "human"
    pushes = []
    monkeypatch.setattr(
        worktree, "push_branch", lambda entry, branch, remote="origin": pushes.append(remote) or 0
    )
    fakebd.seed("mr-30", title="t")
    work.claim(bead="mr-30", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-30"), "feat: x")

    work.submit(bead="mr-30", hive="myrepo")

    assert pushes == ["origin"]  # the fork — never upstream, whatever gate is configured


def test_guard_fork_remote_refuses_when_resolved_to_upstream():
    """Defense in depth: even if config ever resolved an external hive's push target to
    `upstream`, the caller-side guard catches it before `worktree.push_branch` is invoked."""
    with pytest.raises(typer.Exit):
        work._guard_fork_remote({"kind": "external"}, worktree.UPSTREAM_REMOTE)


def test_guard_fork_remote_allows_the_fork_remote():
    work._guard_fork_remote({"kind": "external"}, "origin")  # no raise


def test_guard_fork_remote_is_a_noop_for_non_external_hives():
    # Not our rail to enforce for a same-repo-family push (e.g. `landing: pr`).
    work._guard_fork_remote({"kind": "personal"}, worktree.UPSTREAM_REMOTE)  # no raise


# ---- work land: PR-merged completion (bh-v0wu) --------------------------------


def _pr_pending(hive, fakebd, bead):
    """Take a bead through the pr landing path to the pr-pending condition."""
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    fakebd.seed(bead, title="t")
    _take_to_approved(hive, fakebd, bead)
    work.merge(bead=bead, hive="myrepo", rm=False, molecule=False)


def test_land_closes_bead_and_resolves_gate_when_pr_merged(hive, fakebd, fakegh):
    """Once GitHub reports the landing PR MERGED, land resolves the gh:pr gate and closes the
    bead with close_reason 'merged' — the squash-proof signal prune's is_landed honors."""
    _pr_pending(hive, fakebd, "mr-30")
    fakegh.prs = [
        {"number": 7, "url": fakegh.create_url, "state": "MERGED", "mergedAt": "2026-07-17T00:00Z"}
    ]

    work.land(bead="mr-30", hive="myrepo")

    assert fakebd.beads["mr-30"]["status"] == "closed"
    assert fakebd.beads["mr-30"]["close_reason"] == "merged"
    assert all(g["status"] != "open" for g in fakebd.gates if "pr-merge" in g["description"])


def test_land_prunes_the_newly_safe_worktree(hive, fakebd, fakegh):
    """PR completion records ``merged`` then reclaims the now-SAFE worker seat itself."""
    _pr_pending(hive, fakebd, "mr-33")
    target = _wt(hive, "mr-33")
    assert target.exists()
    head = _git("rev-parse", "HEAD", cwd=target).stdout.strip()
    fakegh.prs = [{"number": 9, "url": fakegh.create_url, "state": "MERGED", "headRefOid": head}]

    work.land(bead="mr-33", hive="myrepo")

    assert fakebd.beads["mr-33"]["status"] == "closed"
    assert not target.exists()


def test_land_prune_failure_does_not_mask_completed_landing(
    hive, fakebd, fakegh, monkeypatch, capsys
):
    """Cleanup is post-land hygiene: a failed prune warns but does not undo the close."""
    _pr_pending(hive, fakebd, "mr-34")
    fakegh.prs = [
        {"number": 10, "url": fakegh.create_url, "state": "MERGED", "mergedAt": "2026-07-17T00:00Z"}
    ]

    def broken_prune(*, hive):
        assert hive == "mr"
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr(worktree, "prune", broken_prune)

    work.land(bead="mr-34", hive="myrepo")

    assert fakebd.beads["mr-34"]["status"] == "closed"
    assert "automatic worktree prune for mr failed" in capsys.readouterr().err


def test_land_refuses_while_pr_unmerged(hive, fakebd, fakegh):
    """Completion is driven by PR STATE: an open PR refuses the land and the bead stays open."""
    _pr_pending(hive, fakebd, "mr-31")
    fakegh.prs = [{"number": 7, "url": fakegh.create_url, "state": "OPEN", "mergedAt": None}]

    with pytest.raises(typer.Exit):
        work.land(bead="mr-31", hive="myrepo")

    assert fakebd.beads["mr-31"]["status"] != "closed"
    assert any(g["status"] == "open" and "pr-merge" in g["description"] for g in fakebd.gates)


def test_land_refuses_non_pr_pending_bead(hive, fakebd, fakegh):
    """land only completes a pr landing — a bead never taken through merge/finish refuses."""
    fakebd.seed("mr-32", title="t")

    with pytest.raises(typer.Exit):
        work.land(bead="mr-32", hive="myrepo")

    assert fakegh.calls == []  # refused before any gh probe


def test_land_epic_closes_with_molecule_landed_reason(hive, fakebd, fakegh):
    """An epic landed via PR closes with 'molecule landed' (local-land parity)."""
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    work.finish(epic="mr-1", hive="myrepo")
    fakegh.prs = [{"number": 8, "url": "https://github.com/myorg/myrepo/pull/8", "state": "MERGED"}]

    work.land(bead="mr-1", hive="myrepo")

    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert fakebd.beads["mr-1"]["close_reason"] == "molecule landed"


# ---- worktree mark-landed: operator escape hatch (bh-v0wu) --------------------


def test_mark_landed_closes_open_bead_with_merged_reason(hive, fakebd):
    fakebd.seed("mr-40", title="t")

    worktree.mark_landed("myrepo", "mr-40")

    assert fakebd.beads["mr-40"]["status"] == "closed"
    assert fakebd.beads["mr-40"]["close_reason"] == "merged"


def test_mark_landed_accepts_branch_ref(hive, fakebd):
    fakebd.seed("mr-41", title="t")

    worktree.mark_landed("myrepo", "wt/bead/issue/mr-41")

    assert fakebd.beads["mr-41"]["close_reason"] == "merged"


def test_mark_landed_restamps_wrong_close_reason(hive, fakebd):
    """A bead closed for another reason is reopened + reclosed so close_reason 'merged' becomes
    authoritative (bd has no close-reason edit)."""
    fakebd.seed("mr-42", title="t", status="closed", close_reason="wontfix")

    worktree.mark_landed("myrepo", "mr-42")

    assert fakebd.did("reopen", "mr-42")
    assert fakebd.beads["mr-42"]["status"] == "closed"
    assert fakebd.beads["mr-42"]["close_reason"] == "merged"


def test_mark_landed_noop_when_already_landed(hive, fakebd):
    fakebd.seed("mr-43", title="t", status="closed", close_reason="molecule landed")

    worktree.mark_landed("myrepo", "mr-43")

    assert fakebd.beads["mr-43"]["close_reason"] == "molecule landed"  # untouched
    assert not fakebd.did("close", "mr-43")


def _landed_tip(hive, bead):
    return git_linkage.landed_tip_from_data(bd_mod.show(bead, hive.main))


def test_mark_landed_records_the_tip_of_an_already_landed_bead_once(hive, fakebd, capsys):
    branch = _two_commit_bead(hive, fakebd, "mr-43")
    fakebd.beads["mr-43"].update(status="closed", close_reason="molecule landed")

    for _ in range(2):
        worktree.mark_landed("myrepo", "mr-43")
        assert f"vouches for commit {_tip(hive, branch)}" in capsys.readouterr().out

    assert _landed_tip(hive, "mr-43") == _tip(hive, branch)
    assert git_linkage.read_commits("mr-43", hive.main) == []
    assert len([a for _, a in fakebd.calls if "--set-metadata" in a]) == 1
    assert fakebd.beads["mr-43"]["close_reason"] == "molecule landed"
    assert not fakebd.did("close", "mr-43")


def test_mark_landed_without_a_branch_records_nothing_and_says_so(hive, fakebd, capsys):
    fakebd.seed("mr-43", title="t")

    worktree.mark_landed("myrepo", "mr-43")

    assert fakebd.beads["mr-43"]["close_reason"] == "merged"
    assert _landed_tip(hive, "mr-43") == ""
    assert "no branch wt/bead/issue/mr-43 here: no commit recorded" in capsys.readouterr().out


@pytest.mark.parametrize("closed", [False, True])
def test_mark_landed_fails_when_the_commit_cannot_be_recorded(hive, fakebd, capsys, closed):
    _two_commit_bead(hive, fakebd, "mr-43")
    if closed:
        fakebd.beads["mr-43"].update(status="closed", close_reason="merged")

    def refuse(*_args):
        raise RuntimeError("the store is read-only")

    with hive.monkeypatch.context() as patch:
        patch.setattr(git_linkage, "record_landed_tip", refuse)
        with pytest.raises(typer.Exit) as failed:
            worktree.mark_landed("myrepo", "mr-43")

    assert failed.value.exit_code == 1
    assert "the store is read-only" in capsys.readouterr().err
    assert not fakebd.did("close", "mr-43")
    worktree.mark_landed("myrepo", "mr-43")
    worktree.prune(hive="myrepo")
    assert not _wt(hive, "mr-43").exists()


def test_mark_landed_releases_a_bead_that_waits_on_a_pull_request(hive, fakebd, fakegh):
    """The pull request was merged by hand elsewhere: GitHub has no merged one to show."""
    branch = _squashed_pr(hive, fakebd, fakegh)
    fakegh.prs = []

    worktree.mark_landed("myrepo", "mr-33")

    worktree.prune(hive="myrepo")
    assert not _wt(hive, "mr-33").exists()
    assert not worktree._branch_exists(hive.main, branch)


def _close_calls(fakebd, bead):
    return [(actor, args) for actor, args in fakebd.calls if args[:2] == ["close", bead]]


def test_land_closes_when_the_assignee_seat_is_not_the_actor(hive, fakebd, fakegh):
    """bh-ikygx (#87): land is a dispatcher/merger step, so the dev seat that did the work is
    never the acting identity; bd's assignee guard must not strand the bead open."""
    _pr_pending(hive, fakebd, "mr-31")
    fakebd.beads["mr-31"]["assignee"] = "dev/other"
    fakebd.close_actor_guard.add("mr-31")
    fakegh.prs = [
        {"number": 7, "url": fakegh.create_url, "state": "MERGED", "mergedAt": "2026-07-17T00:00Z"}
    ]

    work.land(bead="mr-31", hive="myrepo")

    assert fakebd.beads["mr-31"]["status"] == "closed"
    assert fakebd.beads["mr-31"]["close_reason"] == "merged"
    assert _close_calls(fakebd, "mr-31")[0][0] == "dev/other"
    assert not any("--force" in args for _a, args in _close_calls(fakebd, "mr-31"))


def test_land_failure_names_mark_landed_not_bd_force(hive, fakebd, fakegh, capsys):
    _pr_pending(hive, fakebd, "mr-32")
    fakebd.close_always_fails.add("mr-32")
    fakegh.prs = [
        {"number": 7, "url": fakegh.create_url, "state": "MERGED", "mergedAt": "2026-07-17T00:00Z"}
    ]

    with pytest.raises(typer.Exit):
        work.land(bead="mr-32", hive="myrepo")

    err = capsys.readouterr().err
    assert "worktree mark-landed mr-32" in err
    assert "--force" not in err and "close it manually" not in err


def test_mark_landed_by_another_seat_closes_and_records_the_actor(hive, fakebd):
    fakebd.seed("mr-44", title="t", assignee="dev/other")
    fakebd.close_actor_guard.add("mr-44")

    worktree.mark_landed("myrepo", "mr-44", "disp/boss")

    assert fakebd.beads["mr-44"]["status"] == "closed"
    assert fakebd.beads["mr-44"]["close_reason"] == "merged"
    assert _close_calls(fakebd, "mr-44")[-1][0] == "disp/boss"


def test_mark_landed_honours_as_for_the_unassigned_case(hive, fakebd):
    fakebd.seed("mr-45", title="t")

    worktree.mark_landed("myrepo", "mr-45", "merge/m1")

    assert _close_calls(fakebd, "mr-45")[0][0] == "merge/m1"


def test_mark_landed_refuses_a_different_dev_seat(hive, fakebd, capsys):
    fakebd.seed("mr-46", title="t", assignee="dev/other")

    with pytest.raises(typer.Exit):
        worktree.mark_landed("myrepo", "mr-46", "dev/intruder")

    assert fakebd.beads["mr-46"].get("status") != "closed"
    assert "--force" not in capsys.readouterr().err


def test_mark_landed_dev_seat_refusal_names_bh_dev_not_a_nonexistent_as_flag(hive, fakebd, capsys):
    fakebd.seed("mr-48", title="t", assignee="dev/other")

    with pytest.raises(typer.Exit):
        worktree.mark_landed("myrepo", "mr-48", "dev/intruder")

    err = capsys.readouterr().err
    assert "BH_DEV=disp/<name>" in err
    assert "--as" not in err


def test_claim_still_refuses_another_actors_bead(hive, fakebd):
    fakebd.seed("mr-47", title="t")
    work.claim(bead="mr-47", as_="dev/one", hive="myrepo")

    with pytest.raises(typer.Exit):
        work.claim(bead="mr-47", as_="dev/two", hive="myrepo")


# ---- worktree mark-abandoned: authoritative terminal disposition -----------


def test_mark_abandoned_retained_writes_outgoing_relation_and_is_idempotent(hive, fakebd, capsys):
    fakebd.seed("mr-old", title="old")
    fakebd.seed("mr-port", title="port")

    worktree.mark_abandoned("myrepo", "mr-old", "pivot", retained_for="mr-port")
    first_call_count = len(fakebd.calls)
    worktree.mark_abandoned("myrepo", "mr-old", "pivot", retained_for="mr-port")

    assert fakebd.beads["mr-old"]["dependencies"] == [
        {"depends_on_id": "mr-port", "type": "relates-to"}
    ]
    assert fakebd.beads["mr-old"]["close_reason"] == (
        "bh:worktree-disposition:v1;state=retained;reason=pivot;citing=mr-port"
    )
    assert ["dep", "add", "mr-old", "mr-port", "-t", "relates-to"] in [
        args for _actor, args in fakebd.calls
    ]
    assert ["dep", "add", "mr-port", "mr-old", "-t", "relates-to"] not in [
        args for _actor, args in fakebd.calls
    ]
    repeat_calls = [args for _actor, args in fakebd.calls[first_call_count:]]
    assert not [args for args in repeat_calls if args and args[0] in {"dep", "close", "reopen"}]
    output = capsys.readouterr().out
    assert "already exists" not in output
    assert "nothing to do" in output


def test_mark_abandoned_superseded_writes_incoming_relation_from_replacement(hive, fakebd):
    fakebd.seed("mr-old", title="old")
    fakebd.seed("mr-new", title="new")

    worktree.mark_abandoned("myrepo", "mr-old", "superseded", superseded_by="mr-new")

    assert fakebd.beads["mr-new"]["dependencies"] == [
        {"depends_on_id": "mr-old", "type": "supersedes"}
    ]
    assert fakebd.beads["mr-old"]["close_reason"].endswith("citing=mr-new")


def test_mark_abandoned_prevalidation_failure_makes_no_mutation(hive, fakebd):
    fakebd.seed("mr-old", title="old")

    with pytest.raises(typer.Exit):
        worktree.mark_abandoned("myrepo", "mr-old", "pivot", retained_for="mr-missing")

    assert fakebd.beads["mr-old"]["status"] == "open"
    assert not fakebd.did("dep", "add")
    assert not fakebd.did("close", "mr-old")


def test_mark_abandoned_relation_failure_happens_before_close_reason_mutation(hive, fakebd):
    fakebd.seed("mr-old", title="old")
    fakebd.seed("mr-port", title="port")
    fakebd.dep_add_fails.add(("mr-old", "mr-port", "relates-to"))

    with pytest.raises(typer.Exit):
        worktree.mark_abandoned("myrepo", "mr-old", "pivot", retained_for="mr-port")

    assert fakebd.beads["mr-old"]["status"] == "open"
    assert "close_reason" not in fakebd.beads["mr-old"]


def test_mark_abandoned_conflicting_edge_is_fail_closed_and_makes_no_mutation(hive, fakebd):
    fakebd.seed(
        "mr-old",
        title="old",
        dependencies=[{"depends_on_id": "mr-port", "type": "blocks"}],
    )
    fakebd.seed("mr-port", title="port")

    with pytest.raises(typer.Exit):
        worktree.mark_abandoned("myrepo", "mr-old", "pivot", retained_for="mr-port")

    assert fakebd.beads["mr-old"]["status"] == "open"
    assert fakebd.beads["mr-old"]["dependencies"] == [
        {"depends_on_id": "mr-port", "type": "blocks"}
    ]
    assert not fakebd.did("close", "mr-old")


def test_mark_abandoned_reclose_failure_compensates_edge_and_original_reason(hive, fakebd):
    fakebd.seed("mr-old", title="old", status="closed", close_reason="wontfix")
    fakebd.seed("mr-port", title="port")
    fakebd.close_failures["mr-old"] = 1

    with pytest.raises(typer.Exit):
        worktree.mark_abandoned("myrepo", "mr-old", "pivot", retained_for="mr-port")

    assert fakebd.beads["mr-old"]["status"] == "closed"
    assert fakebd.beads["mr-old"]["close_reason"] == "wontfix"
    assert fakebd.beads["mr-old"].get("dependencies") == []
    assert fakebd.did("dep", "remove", "mr-old", "mr-port")


# ---- start / finish: epic-only aliases (kickoff + land) ---------------------


def test_start_opens_molecule_and_claims_epic(hive, fakebd):
    """start <epic> --as disp/<id> opens the container AND provisions the coordinator seat
    worktree on wt/bead/epic/<epic> (integration-plane kickoff via ensure kind='epic'), then takes
    the epic seat (in_progress, assigned to the coordinator)."""
    fakebd.seed("mr-epic", title="e", issue_type="epic")
    fakebd.states["mr-epic"] = {"kickoff": "approved"}
    work.start(epic="mr-epic", as_="disp/lead", hive="myrepo")
    assert _mol_listed(hive, "mr-epic") != ""  # container branch opened
    # the coordinator seat worktree is provisioned on the container branch (not a Phase-A no-op)
    seat = worktree.locate(config.load(), "myrepo", "mr-epic", kind="epic")[2]
    assert seat.exists()
    assert (
        _git("rev-parse", "--abbrev-ref", "HEAD", cwd=seat).stdout.strip() == "wt/bead/epic/mr-epic"
    )
    assert fakebd.beads["mr-epic"]["status"] == "in_progress"
    assert fakebd.beads["mr-epic"]["assignee"] == "disp/lead"


def test_finish_lands_nested_epic_onto_workstream_then_workstream_onto_main(hive, fakebd):
    """Recursive land (xn3o.7): finish resolves its target one tier up via integration_base.
    finish <ws>.<epic> lands the child-epic container onto the WORKSTREAM container (not main);
    then finish <ws> lands the workstream container onto main. Top-level epics stay byte-identical
    (their integration_base is main); this proves the nested tier."""
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    # workstream (epic-of-epics) → child epic → leaf issue; all epic-typed containers get a seat.
    fakebd.seed("mr-ws", title="workstream", issue_type="epic")
    fakebd.states["mr-ws"] = {"kickoff": "approved"}
    fakebd.seed("mr-ws.1", title="child epic", issue_type="epic", parent="mr-ws")
    fakebd.states["mr-ws.1"] = {"kickoff": "approved"}
    work.start(epic="mr-ws", as_="disp/ws", hive="myrepo")  # seat wt/bead/epic/mr-ws off main
    work.start(epic="mr-ws.1", as_="disp/e", hive="myrepo")  # seat forked off the workstream

    # the nested container forked off the workstream, not main
    entry = registry.resolve_hive(config.load(), "myrepo")
    assert worktree.integration_base(entry, "mr-ws.1", "main") == "wt/bead/epic/mr-ws"

    # land one leaf INTO the child-epic container
    fakebd.seed("mr-ws.1.1", title="t", parent="mr-ws.1")
    work.claim(bead="mr-ws.1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-ws.1.1"), "feat: mr-ws.1.1")
    work.submit(bead="mr-ws.1.1", hive="myrepo")
    fakebd.approve("mr-ws.1.1")
    work.merge(bead="mr-ws.1.1", hive="myrepo", rm=False, molecule=False)

    ws_before = _git("rev-parse", "wt/bead/epic/mr-ws", cwd=hive.main).stdout.strip()
    work.submit(bead="mr-ws.1", as_="disp/e", hive="myrepo")
    fakebd.resolve_review("mr-ws.1")
    work.finish(epic="mr-ws.1", hive="myrepo")  # lands child epic onto the workstream container

    # the child-epic bubble landed on the WORKSTREAM container, and main is untouched
    ws_after = _git("rev-parse", "wt/bead/epic/mr-ws", cwd=hive.main).stdout.strip()
    assert ws_after != ws_before
    ws_tip = _git("log", "-1", "--format=%s", "wt/bead/epic/mr-ws", cwd=hive.main).stdout.strip()
    assert ws_tip == "chore(merge): molecule mr-ws.1"
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before  # main untouched
    assert fakebd.beads["mr-ws.1"]["status"] == "closed"
    # child container torn down
    assert not worktree._branch_exists(hive.main, "wt/bead/epic/mr-ws.1")

    # now the workstream itself lands onto main (its integration_base is the dotless root → main)
    work.submit(bead="mr-ws", as_="disp/ws", hive="myrepo")
    fakebd.resolve_review("mr-ws")
    work.finish(epic="mr-ws", hive="myrepo")
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=hive.main).stdout.strip() == "main"
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-ws"
    )
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() != main_before  # main advanced
    assert fakebd.beads["mr-ws"]["status"] == "closed"
    assert not worktree._branch_exists(hive.main, "wt/bead/epic/mr-ws")


def test_parent_finish_accounts_for_reviewed_nested_epic_descendants(hive, fakebd, capsys):
    """A nested epic's linked descendant bubbles attribute its full integration in the parent."""
    parent, nested = "mr-nested-parent", "mr-nested-parent.1"
    fakebd.seed(parent, title="parent", issue_type="epic")
    fakebd.states[parent] = {"kickoff": "approved"}
    fakebd.seed(nested, title="nested", issue_type="epic", parent=parent)
    fakebd.states[nested] = {"kickoff": "approved"}
    work.start(epic=parent, as_="disp/parent", hive="myrepo")
    work.start(epic=nested, as_="disp/nested", hive="myrepo")
    _land_epic_child(hive, fakebd, nested, 1)
    work.finish(epic=nested, hive="myrepo")

    capsys.readouterr()
    work.show(bead=parent, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert policy["valid"], policy["errors"]
    assert policy["direct_children"] == policy["integrated_children"] == 1

    work.submit(bead=parent, as_="disp/parent", hive="myrepo")
    fakebd.resolve_review(parent)
    work.finish(epic=parent, hive="myrepo")
    assert fakebd.beads[parent]["status"] == "closed"


def test_parent_finish_accepts_nested_epic_landed_before_container_open(hive, fakebd, capsys):
    """A nested molecule already in the integration base needs no duplicate parent bubble."""
    parent, nested = "mr-prior-parent", "mr-prior-parent.1"
    fakebd.seed(parent, title="parent", issue_type="epic")
    fakebd.states[parent] = {"kickoff": "approved"}
    fakebd.seed(nested, title="nested", issue_type="epic", parent=parent)
    fakebd.states[nested] = {"kickoff": "approved"}
    work.start(epic=nested, as_="disp/nested", hive="myrepo")
    _land_epic_child(hive, fakebd, nested, 1)
    work.finish(epic=nested, hive="myrepo")

    # The parent container opens only after the nested molecule's land bubble reached main.
    work.start(epic=parent, as_="disp/parent", hive="myrepo")
    _land_epic_child(hive, fakebd, parent, 2)
    capsys.readouterr()
    work.show(bead=parent, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert policy["valid"], policy["errors"]
    assert policy["direct_children"] == policy["integrated_children"] == 2

    work.submit(bead=parent, as_="disp/parent", hive="myrepo")
    fakebd.resolve_review(parent)
    work.finish(epic=parent, hive="myrepo")
    assert fakebd.beads[parent]["status"] == "closed"


def test_parent_history_rejects_unlinked_commit_inside_nested_epic(hive, fakebd, capsys):
    """Recursive descendant linkage must not bless unrelated commits inside a nested bubble."""
    parent, nested = "mr-nested-unlinked", "mr-nested-unlinked.1"
    fakebd.seed(parent, title="parent", issue_type="epic")
    fakebd.states[parent] = {"kickoff": "approved"}
    fakebd.seed(nested, title="nested", issue_type="epic", parent=parent)
    fakebd.states[nested] = {"kickoff": "approved"}
    work.start(epic=parent, as_="disp/parent", hive="myrepo")
    work.start(epic=nested, as_="disp/nested", hive="myrepo")
    _land_epic_child(hive, fakebd, nested, 1)

    nested_seat = worktree.locate(config.load(), "myrepo", nested, kind="epic")[2]
    _commit(nested_seat, "chore: unlinked nested noise", fname="unlinked.txt")
    parent_seat = _wt(hive, parent)
    _git(
        "merge",
        "--no-ff",
        f"wt/bead/epic/{nested}",
        "-m",
        f"chore(merge): molecule {nested}",
        cwd=parent_seat,
    )
    bubble = _git("rev-parse", "HEAD", cwd=parent_seat).stdout.strip()
    fakebd.beads[nested].update(
        status="closed",
        close_reason="molecule landed",
        metadata={"git.commits": json.dumps([bubble])},
    )

    capsys.readouterr()
    work.show(bead=parent, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert any("not linked" in error for error in policy["errors"]), policy["errors"]


def test_parent_history_rejects_submitted_unapproved_nested_descendant(hive, fakebd, capsys):
    """Submit linkage alone cannot make an unapproved nested descendant reviewed provenance."""
    parent, nested, child = (
        "mr-nested-pending",
        "mr-nested-pending.1",
        "mr-nested-pending.1.1",
    )
    fakebd.seed(parent, title="parent", issue_type="epic")
    fakebd.states[parent] = {"kickoff": "approved"}
    fakebd.seed(nested, title="nested", issue_type="epic", parent=parent)
    fakebd.states[nested] = {"kickoff": "approved"}
    work.start(epic=parent, as_="disp/parent", hive="myrepo")
    work.start(epic=nested, as_="disp/nested", hive="myrepo")

    fakebd.seed(child, title="pending child", parent=nested)
    work.claim(bead=child, as_="dev/child", hive="myrepo")
    _commit(_wt_of(hive, child), "fix(child): submitted only", fname="pending.txt")
    work.submit(bead=child, as_="dev/child", hive="myrepo")
    nested_seat = worktree.locate(config.load(), "myrepo", nested, kind="epic")[2]
    _git("merge", "--ff-only", f"wt/bead/issue/{child}", cwd=nested_seat)

    parent_seat = _wt(hive, parent)
    _git(
        "merge",
        "--no-ff",
        f"wt/bead/epic/{nested}",
        "-m",
        f"chore(merge): molecule {nested}",
        cwd=parent_seat,
    )
    bubble = _git("rev-parse", "HEAD", cwd=parent_seat).stdout.strip()
    fakebd.beads[nested].update(
        status="closed",
        close_reason="molecule landed",
        metadata={"git.commits": json.dumps([bubble])},
    )

    capsys.readouterr()
    work.show(bead=parent, view=["log"], json_out=True, hive="myrepo")
    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert not policy["valid"]
    assert any("not linked" in error for error in policy["errors"]), policy["errors"]


def _early_main_landing(
    hive,
    fakebd,
    epic,
    kind,
    subject=None,
    reverse_parents=False,
    linkage="recorded",
    off_chain=False,
):
    """Land a reviewed leaf (or shared batch) on main outside the container, then refresh the epic.

    Real git throughout: the reviewed branch is hand-merged onto ``main`` under its canonical
    lifecycle subject (the interim-landing shape), the container has already diverged through a
    lifecycle child merge, and the next claim refreshes the container from main through the
    supported lifecycle.  Returns ``(members, bubble_sha)``; the final child is left submitted and
    approved but not yet merged.

    ``linkage`` shapes the members' append-only ``git.commits`` the way real lifecycles leave it:
    ``recorded`` (the submitted commits + bubble), ``bubble-only`` (the production batch shape),
    ``pre-refine`` / ``pre-rebase`` (a superseded identity recorded at an earlier submit, still a
    real object but reachable from neither bubble parent), ``missing`` (a pruned object) and
    ``stale-only`` (only superseded identities + bubble).  ``off_chain`` lands the bubble on a
    side branch which main then absorbs through a second parent, so the bubble is in main but off
    its first-parent chain.
    """
    fakebd.seed(epic, title="epic", issue_type="epic")
    fakebd.states[epic] = {"kickoff": "approved"}
    work.start(epic=epic, as_=f"disp/{epic}", hive="myrepo")
    if kind == "bead":
        members = [f"{epic}.1"]
        fakebd.seed(members[0], title="early leaf", parent=epic)
        work.claim(bead=members[0], as_="dev/early", hive="myrepo")
        _commit(_wt_of(hive, members[0]), f"feat: {members[0]}", fname="early.txt")
        work.submit(bead=members[0], as_="dev/early", hive="myrepo")
        fakebd.resolve_review(members[0])
        branch, name = f"wt/bead/issue/{members[0]}", f"bead {members[0]}"
    else:
        members = [f"{epic}.1", f"{epic}.2"]
        for member in members:
            fakebd.seed(member, title="early member", parent=epic, labels=["batch:early"])
        work.claim(bead="", as_="", group=",".join(members), hive="myrepo")
        _commit(_batch_wt(hive, "early"), "feat: early a", fname="early-a.txt")
        _commit(_batch_wt(hive, "early"), "feat: early b", fname="early-b.txt")
        work.submit(bead="", group=",".join(members), hive="myrepo")
        fakebd.resolve_review(members[0])
        branch, name = "wt/batch/early", "batch early"
    # The molecule's own lifecycle work diverges the container from main.
    _land_epic_child(hive, fakebd, epic, 9)
    wt = _wt_of(hive, members[0]) if kind == "bead" else _batch_wt(hive, "early")
    superseded = _supersede_tip(hive, wt, linkage)
    message = subject or f"chore(merge): {name}"
    if reverse_parents:  # main must move on, or the reversed merge fast-forwards (no merge commit)
        _commit(hive.main, "chore: main moves on", fname="main-moves.txt")
    prior = _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip()
    if reverse_parents:  # the work as first parent, the prior main as second
        _git("checkout", "-q", "-B", "scratch-reversed", branch, cwd=hive.main)
        _git("merge", "--no-ff", prior, "-m", message, cwd=hive.main)
        reversed_tip = _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip()
        _git("checkout", "-q", "main", cwd=hive.main)
        _git("reset", "-q", "--hard", reversed_tip, cwd=hive.main)
    elif off_chain:
        _git("checkout", "-q", "-B", "scratch-side", prior, cwd=hive.main)
        _commit(hive.main, "chore: side work", fname="side.txt")
        _git("merge", "--no-ff", branch, "-m", message, cwd=hive.main)
        _git("checkout", "-q", "main", cwd=hive.main)
        _commit(hive.main, "chore: main moves on", fname="main-moves.txt")
        _git("merge", "--no-ff", "scratch-side", "-m", "chore: absorb side", cwd=hive.main)
    else:
        _git("merge", "--no-ff", branch, "-m", message, cwd=hive.main)
    bubble = _git(
        "rev-parse", "scratch-side" if off_chain else "HEAD", cwd=hive.main
    ).stdout.strip()
    # The child's own non-merge commits, as submit recorded them.
    recorded = _git("rev-list", "--no-merges", branch, "--not", prior, cwd=hive.main).stdout.split()
    if linkage == "bubble-only":
        recorded = []
    elif linkage == "stale-only":
        recorded = superseded
    else:
        recorded = [*superseded, *recorded]
    for member in members:
        # Keep the commits recorded at submit; merge appends the bubble to them.
        fakebd.beads[member].update(
            status="closed",
            close_reason="merged" if kind == "bead" else "merged in batch early",
            metadata={"git.commits": json.dumps([*recorded, bubble])},
        )
    # A later dispatch refreshes the diverged container from main (non-ff refresh bubble).
    later = f"{epic}.10"
    fakebd.seed(later, title="later child", parent=epic)
    work.claim(bead=later, as_="dev/later", hive="myrepo")
    _commit(_wt_of(hive, later), f"feat: {later}", fname="later.txt")
    work.submit(bead=later, as_="dev/later", hive="myrepo")
    fakebd.resolve_review(later)
    return members, bubble


def _supersede_tip(hive, wt, linkage):
    """Rewrite the reviewed tip in ``wt`` and return the superseded identity ``git.commits`` kept.

    ``pre-refine`` amends the tip in place (refine folding a checkpoint); ``pre-rebase`` and
    ``stale-only`` replay the branch onto a newer ``main`` (merge-time replay records both
    identities); ``missing`` returns a well-formed SHA whose object does not exist.  The old
    identities stay real objects reachable from neither parent of the bubble that later lands the
    rewritten tip.
    """
    if linkage == "missing":
        return ["0123456789abcdef0123456789abcdef01234567"]
    if linkage not in ("pre-refine", "pre-rebase", "stale-only"):
        return []
    old = _git("rev-parse", "HEAD", cwd=wt).stdout.strip()
    if linkage == "pre-refine":
        _git("commit", "-q", "--amend", "-m", "feat: refined digest", cwd=wt)
    else:
        _commit(hive.main, "chore: upstream moves on", fname="upstream.txt")
        _git("rebase", "-q", "main", cwd=wt)
    assert _git("rev-parse", "HEAD", cwd=wt).stdout.strip() != old
    return [old]


def _epic_policy(capsys, epic):
    capsys.readouterr()
    work.show(bead=epic, view=["log"], json_out=True, hive="myrepo")
    return json.loads(capsys.readouterr().out)["history_policy"]


@pytest.mark.parametrize(
    ("kind", "linkage"),
    [("bead", "recorded"), ("batch", "recorded"), ("bead", "pre-refine"), ("batch", "pre-rebase")],
)
def test_finish_accepts_leaf_or_batch_landed_on_main_before_container_refresh(
    hive, fakebd, capsys, kind, linkage
):
    """A reviewed leaf/batch bubble already in main needs no second integration at finish.

    Superseded identities in the append-only linkage (pre-refine, pre-rebase) must not turn the
    proof into a false refusal.
    """
    epic = f"mr-early-{kind}-{linkage}"
    members, bubble = _early_main_landing(hive, fakebd, epic, kind, linkage=linkage)
    later = f"{epic}.10"
    work.merge(bead=later, hive="myrepo", rm=False, molecule=False)
    refresh = _git("log", "--merges", "--format=%s", f"wt/bead/epic/{epic}", cwd=hive.main).stdout
    assert f"chore(merge): refresh wt/bead/epic/{epic} from main" in refresh

    policy = _epic_policy(capsys, epic)
    assert policy["valid"], policy["errors"]
    assert policy["direct_children"] == len(members) + 2

    work.submit(bead=epic, as_=f"disp/{epic}", hive="myrepo")
    fakebd.resolve_review(epic)
    work.finish(epic=epic, hive="myrepo")
    assert fakebd.beads[epic]["status"] == "closed"
    # No duplicate merge and no provenance rewrite of the early landing.
    log = _git("log", "--format=%s", "main", cwd=hive.main).stdout.splitlines()
    early = f"chore(merge): bead {members[0]}" if kind == "bead" else "chore(merge): batch early"
    assert log.count(early) == 1
    for member in members:
        assert json.loads(fakebd.beads[member]["metadata"]["git.commits"])[-1] == bubble


MISSING_INTEGRATION = "landed direct child missing a reviewed lifecycle integration"


def _break_leaf_proof(hive, fakebd, members, bubble, mutation):
    member = members[0]
    if mutation == "unlinked":
        fakebd.beads[member]["metadata"] = {}
    elif mutation == "raw":  # a plain commit, not a two-parent bubble
        raw = _git("rev-parse", f"{bubble}^2", cwd=hive.main).stdout.strip()
        fakebd.beads[member]["metadata"] = {"git.commits": json.dumps([raw])}
    elif mutation == "unapproved":
        fakebd.beads[member].update(status="in_progress", close_reason="")
    elif mutation == "nonancestor":
        _git("checkout", "-q", "-b", "scratch-nonancestor", f"{bubble}^", cwd=hive.main)
        # Same parents, tree and subject as the bubble: only a pinned, different date keeps the
        # SHA from colliding with the bubble when both land in the same wall-clock second.
        when = "2001-02-03T04:05:06+0000"
        real_run(
            [
                "git",
                "merge",
                "--no-ff",
                f"{bubble}^2",
                "-m",
                f"chore(merge): bead {members[0]}",
            ],
            cwd=str(hive.main),
            check=True,
            capture=True,
            env={**_CLEAN_ENV, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when},
        )
        orphan = _git("rev-parse", "HEAD", cwd=hive.main).stdout.strip()
        assert orphan != bubble
        ancestry = real_run(
            ["git", "merge-base", "--is-ancestor", orphan, "main"],
            cwd=str(hive.main),
            check=False,
            capture=True,
            env=_CLEAN_ENV,
        )
        assert ancestry.returncode == 1, "orphan must not be an ancestor of main"
        _git("checkout", "-q", "main", cwd=hive.main)
        fakebd.beads[member]["metadata"] = {"git.commits": json.dumps([orphan])}


@pytest.mark.parametrize("mutation", ["unlinked", "raw", "unapproved", "nonancestor"])
def test_leaf_landed_on_main_proof_refuses_broken_provenance(hive, fakebd, capsys, mutation):
    epic = f"mr-neg-{mutation}"
    members, bubble = _early_main_landing(hive, fakebd, epic, "bead")
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    _break_leaf_proof(hive, fakebd, members, bubble, mutation)

    policy = _epic_policy(capsys, epic)
    if mutation == "unapproved":  # not landed: never credited as an integrated child
        assert policy["integrated_children"] < policy["direct_children"]
        work.submit(bead=epic, as_=f"disp/{epic}", hive="myrepo")
        fakebd.resolve_review(epic)
        with pytest.raises(typer.Exit):
            work.finish(epic=epic, hive="myrepo")
        assert fakebd.beads[epic]["status"] != "closed"
    else:
        assert not policy["valid"]
        assert any(MISSING_INTEGRATION in error for error in policy["errors"]), policy["errors"]


def test_leaf_landed_on_main_proof_refuses_noncanonical_subject(hive, fakebd, capsys):
    epic = "mr-neg-subject"
    members, _ = _early_main_landing(
        hive, fakebd, epic, "bead", subject="chore(merge): merged early leaf"
    )
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    policy = _epic_policy(capsys, epic)
    assert not policy["valid"]
    assert any(MISSING_INTEGRATION in error for error in policy["errors"]), policy["errors"]


def test_batch_landed_on_main_proof_refuses_wrong_member(hive, fakebd, capsys):
    """A child that does not carry the bubble's batch label cannot borrow its provenance."""
    epic = "mr-neg-wrong-member"
    members, bubble = _early_main_landing(hive, fakebd, epic, "batch")
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    fakebd.beads[members[1]]["labels"] = ["batch:other"]
    policy = _epic_policy(capsys, epic)
    assert not policy["valid"]
    assert any(error == f"{MISSING_INTEGRATION}: {members[1]}" for error in policy["errors"]), (
        policy["errors"]
    )


def test_leaf_landed_on_main_proof_refuses_other_beads_bubble(hive, fakebd, capsys):
    """A bubble naming a different bead is not this leaf's integration."""
    epic = "mr-neg-other-bead"
    members, _ = _early_main_landing(
        hive, fakebd, epic, "bead", subject="chore(merge): bead mr-somebody-else"
    )
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    policy = _epic_policy(capsys, epic)
    assert not policy["valid"]
    assert any(MISSING_INTEGRATION in error for error in policy["errors"]), policy["errors"]


@pytest.mark.parametrize("kind", ["bead", "batch"])
def test_landed_on_main_proof_refuses_reversed_parents(hive, fakebd, capsys, kind):
    """Canonical subject + two parents + linked metadata, but the work is the first parent.

    Main advances first, so the reversed merge is a real two-parent commit (bead tip first), and
    the linked commits reachable from the first parent are refused outright.
    """
    epic = f"mr-neg-reversed-{kind}-recorded"
    members, bubble = _early_main_landing(
        hive, fakebd, epic, kind, reverse_parents=True, linkage="recorded"
    )
    parents = _git("rev-list", "--parents", "-n", "1", bubble, cwd=hive.main).stdout.split()[1:]
    assert len(parents) == 2  # a real merge, not a fast-forward
    ahead = _git("rev-list", "--count", f"{parents[0]}..{parents[1]}", cwd=hive.main)
    assert int(ahead.stdout) > 0  # main moved on: the second parent adds something
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    policy = _epic_policy(capsys, epic)
    assert not policy["valid"]
    expected = f"{MISSING_INTEGRATION}: {', '.join(members)}"
    assert expected in policy["errors"], policy["errors"]


@pytest.mark.parametrize(("kind", "linkage"), [("bead", "bubble-only"), ("batch", "stale-only")])
def test_landed_on_main_proof_accepts_reversed_bubble_only_residual(
    hive, fakebd, capsys, kind, linkage
):
    """Pins the documented bubble-only fallback residual as CURRENT behaviour, not a goal.

    With no carried linked commit, the proof falls back to the bubble's position (see the
    ``_bubble_carries_child_commits`` docstring in ``work_logic.py``): a reversed merge whose
    second parent introduces something and which sits on base's first-parent chain is accepted.
    A later change to that must update this test deliberately.
    """
    epic = f"mr-residual-reversed-{kind}-{linkage}"
    members, bubble = _early_main_landing(
        hive, fakebd, epic, kind, reverse_parents=True, linkage=linkage
    )
    assert len(_git("rev-list", "--parents", "-n", "1", bubble, cwd=hive.main).stdout.split()) == 3
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    policy = _epic_policy(capsys, epic)
    assert policy["valid"], policy["errors"]
    assert policy["integrated_children"] == policy["direct_children"] == len(members) + 2


@pytest.mark.parametrize("kind", ["bead", "batch"])
@pytest.mark.parametrize(
    "linkage", ["bubble-only", "pre-refine", "pre-rebase", "missing", "stale-only"]
)
def test_landed_on_main_proof_tolerates_superseded_linkage(hive, fakebd, capsys, kind, linkage):
    """Append-only linkage keeps superseded and pruned identities; the proof ignores them.

    Each shape is a child legitimately landed on main's first-parent chain, so it is credited.
    """
    epic = f"mr-stale-{kind}-{linkage}"
    members, _ = _early_main_landing(hive, fakebd, epic, kind, linkage=linkage)
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    policy = _epic_policy(capsys, epic)
    assert policy["valid"], policy["errors"]
    assert policy["integrated_children"] == policy["direct_children"] == len(members) + 2


@pytest.mark.parametrize(
    ("linkage", "credited"), [("recorded", True), ("bubble-only", False), ("stale-only", False)]
)
def test_landed_off_first_parent_chain_needs_commit_level_proof(
    hive, fakebd, capsys, linkage, credited
):
    """Off base's first-parent chain, only a carried linked commit proves the integration."""
    epic = f"mr-off-chain-{linkage}"
    _early_main_landing(hive, fakebd, epic, "bead", linkage=linkage, off_chain=True)
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    policy = _epic_policy(capsys, epic)
    if credited:
        assert policy["valid"], policy["errors"]
    else:
        assert not policy["valid"]
        assert f"{MISSING_INTEGRATION}: {epic}.1" in policy["errors"], policy["errors"]


def test_landed_on_main_and_container_integration_is_flagged_duplicate(
    hive, fakebd, capsys, monkeypatch
):
    """A child credited by both a container bubble and the base proof is integrated twice."""
    epic = "mr-neg-duplicate"
    members, _ = _early_main_landing(hive, fakebd, epic, "bead")
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    assert _epic_policy(capsys, epic)["valid"]  # each child in only one set: no false reject

    # `.10` was integrated by a container bubble; claim the base proof also covers it.
    real = work_logic._landed_bubble_on_base
    monkeypatch.setattr(
        work_logic,
        "_landed_bubble_on_base",
        lambda entry, child, base: str(child.get("id")) == f"{epic}.10" or real(entry, child, base),
    )
    policy = _epic_policy(capsys, epic)
    assert not policy["valid"]
    assert f"direct child integrated more than once: {epic}.10" in policy["errors"]


def test_leaf_landed_on_main_proof_keeps_malformed_refresh_refusal(hive, fakebd, capsys):
    epic = "mr-neg-refresh"
    _early_main_landing(hive, fakebd, epic, "bead")
    work.merge(bead=f"{epic}.10", hive="myrepo", rm=False, molecule=False)
    _add_noncanonical_refresh_after_dispatch(hive, epic)
    policy = _epic_policy(capsys, epic)
    assert not policy["valid"]
    assert any("unsafe container refresh" in error for error in policy["errors"]), policy["errors"]


def test_nested_finish_rejects_noncanonical_parent_container_refresh(hive, fakebd, capsys):
    """A nested molecule cannot finish into a parent container corrupted after its dispatch."""
    parent, nested = "mr-parent-late-refresh", "mr-parent-late-refresh.1"
    fakebd.seed(parent, title="parent", issue_type="epic")
    fakebd.states[parent] = {"kickoff": "approved"}
    fakebd.seed(nested, title="nested", issue_type="epic", parent=parent)
    fakebd.states[nested] = {"kickoff": "approved"}
    work.start(epic=parent, as_="disp/parent", hive="myrepo")
    _commit(_wt(hive, parent), "chore(mol): establish parent", fname="parent.txt")
    work.start(epic=nested, as_="disp/nested", hive="myrepo")
    _land_epic_child(hive, fakebd, nested, 1)
    work.submit(bead=nested, as_="disp/nested", hive="myrepo")
    fakebd.resolve_review(nested)
    _add_noncanonical_refresh_after_dispatch(hive, parent)

    capsys.readouterr()
    with pytest.raises(typer.Exit):
        work.finish(epic=nested, hive="myrepo")
    err = capsys.readouterr().err
    assert "unsafe container refresh" in err
    assert f"finish molecule {nested} into wt/bead/epic/{parent}" in err
    assert fakebd.beads[nested]["status"] != "closed"


def test_finish_tears_down_coordinator_seat(hive, fakebd):
    """finish tears the seat down after the land: the coordinator worktree is removed AND the
    container branch wt/bead/epic/<epic> is deleted (mirrors merge --rm)."""
    fakebd.seed("mr-1", title="epic", issue_type="epic")
    fakebd.states["mr-1"] = {"kickoff": "approved"}
    work.start(epic="mr-1", as_="disp/lead", hive="myrepo")
    seat = worktree.locate(config.load(), "myrepo", "mr-1", kind="epic")[2]
    assert seat.exists()  # provisioned by start

    # land one child INTO the container so the molecule is non-empty + complete
    fakebd.seed("mr-1.1", title="t", parent="mr-1")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: mr-1.1")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)

    work.finish(epic="mr-1", hive="myrepo")

    assert not seat.exists()  # seat worktree torn down
    assert not worktree._branch_exists(hive.main, "wt/bead/epic/mr-1")  # container branch deleted
    assert fakebd.beads["mr-1"]["status"] == "closed"


def _finish_epic(hive, fakebd, fakegh):
    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")


def _refinish_landed_epic(hive, fakebd, fakegh):
    """The land happens with the epic held open by a blocker; the re-run reconciles it."""
    fakebd.beads[_TEMPLATE_EPIC]["dependencies"] = [_blocks("mr-blk")]
    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")
    assert fakebd.beads[_TEMPLATE_EPIC]["status"] != "closed"
    fakebd.beads[_TEMPLATE_EPIC]["dependencies"][0]["status"] = "closed"
    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")


def _land_epic_pr(hive, fakebd, fakegh):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")
    fakegh.prs = [{"number": 8, "url": fakegh.create_url, "state": "MERGED"}]
    work.land(bead=_TEMPLATE_EPIC, hive="myrepo")


_EPIC_LANDS = [_finish_epic, _refinish_landed_epic, _land_epic_pr]


def _epic_seat(hive, fakebd):
    """The worktree of an approved epic that is ready to land."""
    seat = _restored_landed_children(hive, fakebd, count=1)
    work.submit(bead=_TEMPLATE_EPIC, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(_TEMPLATE_EPIC)
    assert (seat / "child-1.txt").exists()
    return seat


@pytest.mark.parametrize("land", _EPIC_LANDS)
@pytest.mark.parametrize("state", ["modified", "untracked", "hidden", "export", "unreadable"])
def test_landing_an_epic_keeps_unsaved_work_in_its_worktree(
    hive, fakebd, fakegh, capsys, land, state
):
    """bh-6qoldc: the epic lands and closes, but its worktree and branch stay, reported once
    with a command that removes the worktree."""
    seat = _epic_seat(hive, fakebd)
    if state == "unreadable":
        saved = Path(_git("rev-parse", "--absolute-git-dir", cwd=seat).stdout.strip()) / "index"
    else:
        # `worktree prune`, which a PR land runs next, does not count a bead export as a change
        names = {"modified": "child-1.txt", "export": ".beads/x.jsonl"}
        saved = seat / names.get(state, "notes.md")
        saved.parent.mkdir(exist_ok=True)
    saved.write_text("not committed")
    if state == "hidden":
        _git("config", "status.showUntrackedFiles", "no", cwd=hive.main)
    capsys.readouterr()

    land(hive, fakebd, fakegh)

    assert fakebd.beads[_TEMPLATE_EPIC]["status"] == "closed"
    assert saved.exists() and saved.read_text() == "not committed"
    assert worktree._branch_exists(hive.main, f"wt/bead/epic/{_TEMPLATE_EPIC}")
    captured = capsys.readouterr()
    warnings = [line for line in captured.err.splitlines() if str(seat) in line]
    assert len(warnings) == 1 and "and its branch" in warnings[0]
    assert "failed to delete" not in captured.err
    assert "tore down" not in captured.out and "reaped" not in captured.out

    command = shlex.split(warnings[0].split("`")[1])
    assert command[0] == config.BINARY_ALIAS
    result = CliRunner().invoke(cli.app, command[1:])
    assert result.exit_code == 0, result.output
    assert not seat.exists()


@pytest.mark.parametrize(
    ("setting", "value", "path"),
    [("status.showUntrackedFiles", "no", "notes.md"), ("diff.ignoreSubmodules", "all", "sub/a")],
)
def test_merging_a_bead_keeps_unsaved_work_that_git_config_hides(
    hive, fakebd, capsys, setting, value, path
):
    """bh-6qoldc: the user's git config must not make a worktree with changes look clean."""
    fakebd.seed("mr-10", title="t")
    work.claim(bead="mr-10", as_="", hive="myrepo")
    seat = _wt(hive, "mr-10")
    sub = seat / "sub"  # an embedded repository, committed as a submodule entry
    sub.mkdir()
    _git("init", "-q", cwd=sub)
    _git("config", "user.email", "human@example.com", cwd=sub)
    _git("config", "user.name", "human", cwd=sub)
    _commit(sub, "chore: init", fname="a")
    _commit(seat, "feat: the change")
    work.submit(bead="mr-10", hive="myrepo")
    fakebd.approve("mr-10")
    (seat / path).write_text("not committed")
    _git("config", setting, value, cwd=hive.main)

    work.merge(bead="mr-10", hive="myrepo", rm=True, molecule=False)

    assert fakebd.beads["mr-10"]["status"] == "closed"
    assert (seat / path).exists() and (seat / path).read_text() == "not committed"
    assert f"kept {seat}" in capsys.readouterr().err


@pytest.mark.parametrize("land", _EPIC_LANDS)
def test_landing_an_epic_removes_a_worktree_with_only_ignored_files(
    hive, fakebd, fakegh, capsys, land
):
    seat = _epic_seat(hive, fakebd)
    exclude = hive.main / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text(".venv/\n")
    (seat / ".venv").mkdir()
    (seat / ".venv" / "cache").write_text("x")

    land(hive, fakebd, fakegh)

    assert fakebd.beads[_TEMPLATE_EPIC]["status"] == "closed"
    assert not seat.exists()
    assert "kept" not in capsys.readouterr().err
    if land is not _land_epic_pr:  # a PR land leaves the pushed branch alone
        assert not worktree._branch_exists(hive.main, f"wt/bead/epic/{_TEMPLATE_EPIC}")


# ---- commits made after a land survive prune (bh-h6qhet) --------------------


def _bead_kept_after_merge(hive, fakebd, fakegh):
    """A merged bead whose worktree the merge kept because of an unsaved file."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    seat = _wt(hive, "mr-10")
    (seat / "notes.md").write_text("not committed")
    work.merge(bead="mr-10", hive="myrepo", rm=True, molecule=False)
    return seat, "wt/bead/issue/mr-10"


def _epic_kept_after_finish(hive, fakebd, fakegh):
    seat = _epic_seat(hive, fakebd)
    (seat / "notes.md").write_text("not committed")
    _finish_epic(hive, fakebd, fakegh)
    return seat, f"wt/bead/epic/{_TEMPLATE_EPIC}"


def _on_a_branch(hive, sha):
    return _git("branch", "--contains", sha, cwd=hive.main).stdout.strip()


def _fill_the_live_cap(hive):
    """Provision one more worktree than the cap allows, which prunes first."""
    hive.monkeypatch.setenv("BH_WORKTREES_MAX_LIVE", "1")
    with contextlib.suppress(typer.Exit):
        worktree.add(hive="myrepo", bead="mr-99")


@pytest.mark.parametrize("prune", [lambda hive: worktree.prune(hive="myrepo"), _fill_the_live_cap])
@pytest.mark.parametrize("landed", [_bead_kept_after_merge, _epic_kept_after_finish])
def test_prune_keeps_a_commit_made_after_the_land(hive, fakebd, fakegh, capsys, landed, prune):
    seat, branch = landed(hive, fakebd, fakegh)
    _commit(seat, "feat: saved after the land", fname="notes.md")
    sha = _git("rev-parse", "HEAD", cwd=seat).stdout.strip()
    capsys.readouterr()

    prune(hive)

    assert _on_a_branch(hive, sha), "no branch holds the commit any more"
    assert seat.exists() and worktree._branch_exists(hive.main, branch)


def test_land_keeps_a_commit_made_after_the_pull_request_merged(hive, fakebd, fakegh):
    _pr_pending(hive, fakebd, "mr-33")
    seat = _wt(hive, "mr-33")
    fakegh.prs = [
        {
            "number": 9,
            "state": "MERGED",
            "headRefOid": _git("rev-parse", "HEAD", cwd=seat).stdout.strip(),
        }
    ]
    _commit(seat, "feat: after the pull request", fname="notes.md")
    sha = _git("rev-parse", "HEAD", cwd=seat).stdout.strip()

    work.land(bead="mr-33", hive="myrepo")

    assert _on_a_branch(hive, sha), "no branch holds the commit any more"
    assert seat.exists()


def _tip(hive, branch):
    return _git("rev-parse", branch, cwd=hive.main).stdout.strip()


def _squash(hive, branch):
    """What GitHub's squash merge does to main: one new commit, unrelated to the branch's own.
    The extra file keeps patch-id from matching a branch with a single commit."""
    _git("merge", "--squash", branch, cwd=hive.main)
    (hive.main / "squashed").write_text("x")
    _git("add", "squashed", cwd=hive.main)
    _git("commit", "-qm", "squashed (#9)", cwd=hive.main)


def _two_commit_bead(hive, fakebd, bead):
    """A claimed bead with two commits, so that a squash matches neither of them."""
    fakebd.seed(bead, title="t")
    work.claim(bead=bead, as_="", hive="myrepo")
    _commit(_wt(hive, bead), "feat: one", fname="one")
    _commit(_wt(hive, bead), "feat: two", fname="two")
    return f"wt/bead/issue/{bead}"


def _squashed_pr(hive, fakebd, fakegh):
    """A bead whose pull request was squash-merged and which `work land` has not completed."""
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    branch = _two_commit_bead(hive, fakebd, "mr-33")
    work.submit(bead="mr-33", hive="myrepo")
    fakebd.approve("mr-33")
    work.merge(bead="mr-33", hive="myrepo", rm=False, molecule=False)
    _squash(hive, branch)
    fakegh.prs = [{"number": 9, "state": "MERGED", "headRefOid": _tip(hive, branch)}]
    return branch


def _two_beads_merged(hive, fakebd, edit, fname):
    _commit(hive.main, "chore: base", fname=fname)
    for bead in ("mr-20", "mr-21"):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        edit(bead, _wt(hive, bead))
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    for bead in ("mr-20", "mr-21"):
        work.merge(bead=bead, hive="myrepo", rm=False, molecule=False)
    return "wt/bead/issue/mr-21"


def _landed_by_merge(hive, fakebd, fakegh):
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    work.merge(bead="mr-10", hive="myrepo", rm=False, molecule=False)
    return "wt/bead/issue/mr-10"


def _landed_by_replay(hive, fakebd, fakegh):
    def edit(bead, seat):
        _append(seat, "shared\n")
        if bead == "mr-21":
            _append(seat, "more\n")

    return _two_beads_merged(hive, fakebd, edit, "shared.txt")


def _landed_by_union(hive, fakebd, fakegh):
    hive.cfg_path.write_text(CONFIG_YAML_WITH_UNION)
    return _two_beads_merged(
        hive, fakebd, lambda bead, seat: _append(seat, f"{bead}\n", "notes.txt"), "notes.txt"
    )


def _landed_with_its_epic(hive, fakebd, fakegh):
    _epic_seat(hive, fakebd)
    _finish_epic(hive, fakebd, fakegh)
    return f"wt/bead/issue/{_TEMPLATE_EPIC}.1"


def _landed_with_its_squashed_epic(hive, fakebd, fakegh):
    epic = _landed_epic_pr(hive, fakebd, fakegh)
    _git("worktree", "remove", "--force", str(_wt(hive, _TEMPLATE_EPIC)), cwd=hive.main)
    _git("branch", "-D", epic, cwd=hive.main)
    return f"wt/bead/issue/{_TEMPLATE_EPIC}.1"


def _landed_epic_pr(hive, fakebd, fakegh):
    seat = _epic_seat(hive, fakebd)
    branch = f"wt/bead/epic/{_TEMPLATE_EPIC}"
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")
    _squash(hive, branch)
    fakegh.prs = [{"number": 8, "state": "MERGED", "headRefOid": _tip(hive, branch)}]
    with hive.monkeypatch.context() as patch:
        patch.setattr(worktree, "prune", lambda **_kw: None)
        patch.setattr(worktree, "reclaim_merged", lambda *_a, **_kw: False)
        work.land(bead=_TEMPLATE_EPIC, hive="myrepo")
    assert seat.exists()
    return branch


def _landed_by_pr(hive, fakebd, fakegh):
    branch = _squashed_pr(hive, fakebd, fakegh)
    with hive.monkeypatch.context() as patch:
        patch.setattr(worktree, "prune", lambda **_kw: None)
        work.land(bead="mr-33", hive="myrepo")
    return branch


def _landed_by_assertion(hive, fakebd, fakegh):
    branch = _two_commit_bead(hive, fakebd, "mr-40")
    _squash(hive, branch)
    worktree.mark_landed("myrepo", "mr-40")
    return branch


@pytest.mark.parametrize(
    "landed",
    [
        _landed_by_merge,
        _landed_by_replay,
        _landed_by_union,
        _landed_with_its_epic,
        _landed_with_its_squashed_epic,
        _landed_epic_pr,
        _landed_by_pr,
        _landed_by_assertion,
    ],
)
def test_prune_removes_what_landed_and_keeps_a_later_commit(hive, fakebd, fakegh, capsys, landed):
    """bh-h6qhet: every way to land is still pruned unasked, and none covers a later commit."""
    branch = landed(hive, fakebd, fakegh)
    seat = _wt_of(hive, branch.rsplit("/", 1)[1])
    landed_tip = _tip(hive, branch)
    _commit(seat, "feat: after the land", fname="later")
    capsys.readouterr()

    worktree.prune(hive="myrepo")

    out = capsys.readouterr().out
    assert seat.exists() and worktree._branch_exists(hive.main, branch)
    assert "holds commits not shown to have landed" in out
    assert "worktree mark-landed" in out and "worktree rm" in out
    worktree.status_cmd(hive="myrepo")
    assert "holds commits not shown to have landed" in capsys.readouterr().out

    _git("reset", "-q", "--hard", landed_tip, cwd=seat)
    worktree.prune(hive="myrepo")

    assert not seat.exists() and not worktree._branch_exists(hive.main, branch)


def test_prune_keeps_a_merge_commit_with_an_edit_made_after_the_land(hive, fakebd, fakegh):
    """`git cherry` skips merge commits, so patch-id says nothing about this one's own edit."""
    branch = _landed_by_merge(hive, fakebd, fakegh)
    seat = _wt(hive, "mr-10")
    _commit(hive.main, "chore: other", fname="other")
    _git("merge", "-q", "--no-ff", "--no-commit", "main", cwd=seat)
    _commit(seat, "chore: merge main with an edit", fname="only-here")

    worktree.prune(hive="myrepo")

    assert (seat / "only-here").exists() and worktree._branch_exists(hive.main, branch)


def test_prune_keeps_a_commit_resubmitted_after_the_pull_request_merged(hive, fakebd, fakegh):
    """Submit links the new commit to the bead, but the merged pull request never had it."""
    branch = _squashed_pr(hive, fakebd, fakegh)
    seat = _wt(hive, "mr-33")
    _commit(seat, "feat: resubmitted", fname="later")
    work.submit(bead="mr-33", hive="myrepo")
    assert _tip(hive, branch) in git_linkage.read_commits("mr-33", hive.main)

    work.land(bead="mr-33", hive="myrepo")

    assert fakebd.beads["mr-33"]["close_reason"] == "merged"
    assert seat.exists() and worktree._branch_exists(hive.main, branch)


def _submitted_follow_up(hive, fakebd):
    """After a land that kept the worktree, the user commits and submits: the closed bead gets a
    new review gate, and the new commit is linked."""
    seat, branch = _bead_kept_after_merge(hive, fakebd, None)
    _commit(seat, "feat: follow-up", fname="notes.md")
    work.submit(bead="mr-10", hive="myrepo")
    assert fakebd.beads["mr-10"]["status"] == "closed"
    assert _tip(hive, branch) in git_linkage.read_commits("mr-10", hive.main)
    return seat, branch


def _reopen_and(review):
    """`bh work` reviews an open bead only, so it is reopened first, then closed by hand."""

    def follow_up(hive, fakebd):
        seat, branch = _submitted_follow_up(hive, fakebd)
        bd_mod.routes(hive.main).issue_reopen("mr-10")
        review(fakebd)
        bd_mod.routes(hive.main).issue_close("mr-10", reason="merged")
        assert fakebd.beads["mr-10"]["close_reason"] == "merged"
        return seat, branch

    return follow_up


def _approved_by_gate(hive, fakebd):
    """The gate resolved directly: `bh work approve` refuses a closed bead."""
    seat, branch = _submitted_follow_up(hive, fakebd)
    fakebd.resolve_review("mr-10")
    return seat, branch


_FOLLOW_UPS = {
    "submitted": _submitted_follow_up,
    "approved by its gate": _approved_by_gate,
    "resubmitted, closed by hand": _reopen_and(
        lambda fakebd: work.submit(bead="mr-10", hive="myrepo")
    ),
    "bounced, closed by hand": _reopen_and(
        lambda fakebd: work.bounce("mr-10", message="no", as_="rev/other", hive="myrepo")
    ),
    "approved, closed by hand": _reopen_and(
        lambda fakebd: work.approve(bead="mr-10", as_="rev/other", hive="myrepo")
    ),
}


@pytest.mark.parametrize("prune", [lambda hive: worktree.prune(hive="myrepo"), _fill_the_live_cap])
@pytest.mark.parametrize("follow_up", _FOLLOW_UPS.values(), ids=_FOLLOW_UPS.keys())
def test_prune_keeps_a_submitted_follow_up_that_did_not_land(hive, fakebd, follow_up, prune):
    """Its commit is linked to a bead closed as merged, but linked only means submitted."""
    seat, branch = follow_up(hive, fakebd)

    prune(hive)

    assert seat.exists() and worktree._branch_exists(hive.main, branch)


def test_prune_keeps_a_follow_up_that_merged_main_into_the_branch(hive, fakebd):
    """Submit links the branch's own merge commit. Only a merge OF the tip proves it landed."""
    seat, branch = _bead_kept_after_merge(hive, fakebd, None)
    _commit(seat, "feat: follow-up", fname="notes.md")
    _commit(hive.main, "chore: other", fname="other")
    _git("merge", "-q", "--no-ff", "-m", "chore: merge main", "main", cwd=seat)
    tip = _tip(hive, branch)
    work.submit(bead="mr-10", hive="myrepo")
    assert tip in git_linkage.read_commits("mr-10", hive.main)

    worktree.prune(hive="myrepo")

    assert seat.exists() and _tip(hive, branch) == tip


def test_prune_keeps_a_child_whose_merge_commit_no_longer_exists(hive, fakebd, fakegh):
    branch = _landed_with_its_squashed_epic(hive, fakebd, fakegh)
    pushed = f"refs/remotes/origin/wt/bead/epic/{_TEMPLATE_EPIC}"
    _git("update-ref", "-d", pushed, cwd=hive.main)
    _git("reflog", "expire", "--expire=now", "--all", cwd=hive.main)
    _git("gc", "-q", "--prune=now", cwd=hive.main)
    merged = git_linkage.read_commits(f"{_TEMPLATE_EPIC}.1", hive.main)[-1]
    assert not worktree._ref_sha(hive.main, f"{merged}^{{commit}}")

    worktree.prune(hive="myrepo")

    assert worktree._branch_exists(hive.main, branch)


def test_prune_keeps_a_commit_made_after_mark_landed(hive, fakebd, fakegh):
    """Reopened, given a new commit and closed by hand: the recorded commit is not the tip."""
    branch = _landed_by_assertion(hive, fakebd, fakegh)
    seat = _wt(hive, "mr-40")
    bd_mod.routes(hive.main).issue_reopen("mr-40")
    _commit(seat, "feat: later", fname="later")
    bd_mod.routes(hive.main).issue_close("mr-40", reason="merged")

    worktree.prune(hive="myrepo")
    assert seat.exists() and worktree._branch_exists(hive.main, branch)

    worktree.mark_landed("myrepo", "mr-40")  # vouches for the new tip instead
    worktree.prune(hive="myrepo")
    assert not seat.exists()


def _merge_reset_away(hive, fakebd, fakegh):
    """A child merged into its epic's container, whose merge was then taken out again."""
    container = _restored_landed_children(hive, fakebd, count=1)
    _git("reset", "-q", "--hard", "HEAD^1", cwd=container)
    return f"{_TEMPLATE_EPIC}.1"


def _marked_landed_by_mistake(hive, fakebd, fakegh):
    _two_commit_bead(hive, fakebd, "mr-40")
    worktree.mark_landed("myrepo", "mr-40")
    return "mr-40"


@pytest.mark.parametrize("prune", [lambda hive: worktree.prune(hive="myrepo"), _fill_the_live_cap])
@pytest.mark.parametrize("closed_as", ["superseded", "not planned"])
@pytest.mark.parametrize("recorded", [_merge_reset_away, _marked_landed_by_mistake])
def test_prune_keeps_a_recorded_land_that_the_bead_no_longer_claims(
    hive, fakebd, fakegh, recorded, closed_as, prune
):
    """The bead still records the merge or the mark, but was reopened and closed otherwise."""
    bead = recorded(hive, fakebd, fakegh)
    branch = f"wt/bead/issue/{bead}"
    tip = _tip(hive, branch)
    bd_mod.routes(hive.main).issue_reopen(bead)
    if closed_as == "superseded":
        fakebd.seed("mr-new", title="replacement")
        worktree.mark_abandoned("myrepo", bead, "superseded", superseded_by="mr-new")
    else:
        bd_mod.routes(hive.main).issue_close(bead, reason=closed_as)
    assert fakebd.beads[bead]["status"] == "closed"

    prune(hive)

    assert _wt_of(hive, bead).exists() and worktree._branch_exists(hive.main, branch)
    assert _on_a_branch(hive, tip)


def test_mark_landed_vouches_for_a_submitted_follow_up(hive, fakebd):
    seat, branch = _submitted_follow_up(hive, fakebd)

    worktree.mark_landed("myrepo", "mr-10")

    worktree.prune(hive="myrepo")
    assert not seat.exists() and not worktree._branch_exists(hive.main, branch)


def test_prune_keeps_a_pull_request_landing_it_cannot_check(hive, fakebd, fakegh, capsys):
    _landed_by_pr(hive, fakebd, fakegh)
    hive.monkeypatch.setattr(ghpr, "available", lambda: False)
    capsys.readouterr()

    worktree.prune(hive="myrepo")

    out = capsys.readouterr().out
    assert _wt(hive, "mr-33").exists()
    assert "GitHub could not be checked for its merged pull request" in out
    assert "not shown to have landed" not in out


def test_prune_looks_up_a_pull_request_once(hive, fakebd, fakegh):
    _landed_by_pr(hive, fakebd, fakegh)
    fakegh.calls.clear()

    worktree.prune(hive="myrepo")

    assert [call[:3] for call in fakegh.calls] == [["gh", "pr", "list"]]


def test_an_epic_pull_request_land_leaves_a_later_commit_on_its_branch(hive, fakebd, fakegh):
    seat = _epic_seat(hive, fakebd)
    branch = f"wt/bead/epic/{_TEMPLATE_EPIC}"
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")
    fakegh.prs = [{"number": 8, "state": "MERGED", "headRefOid": _tip(hive, branch)}]
    _commit(seat, "feat: after the pull request", fname="later")
    later = _tip(hive, branch)

    work.land(bead=_TEMPLATE_EPIC, hive="myrepo")
    assert _tip(hive, branch) == later

    worktree.prune(hive="myrepo")
    assert _tip(hive, branch) == later


def test_prune_keeps_an_old_merged_bead_until_mark_landed_vouches(hive, fakebd, capsys):
    """Closed as merged with no record of which commit landed: kept, and the reason shown names
    the command that releases it."""
    branch = _two_commit_bead(hive, fakebd, "mr-10")
    fakebd.beads["mr-10"].update(status="closed", close_reason="merged")
    seat = _wt(hive, "mr-10")

    worktree.prune(hive="myrepo")

    assert seat.exists() and worktree._branch_exists(hive.main, branch)
    command = shlex.split(capsys.readouterr().out.split("if they did, `")[1].split("`")[0])
    assert command[0] == config.BINARY_ALIAS
    result = CliRunner().invoke(cli.app, command[1:])
    assert result.exit_code == 0, result.output
    assert _tip(hive, branch) in result.output

    worktree.prune(hive="myrepo")
    assert not seat.exists() and not worktree._branch_exists(hive.main, branch)


def test_prune_needs_proof_of_the_tip_for_a_superseded_bead(hive, fakebd):
    fakebd.seed("mr-new", title="replacement")
    branch = _two_commit_bead(hive, fakebd, "mr-10")
    worktree.mark_abandoned("myrepo", "mr-10", "superseded", superseded_by="mr-new")

    worktree.prune(hive="myrepo")
    assert _wt(hive, "mr-10").exists()

    _git("checkout", "-q", "main", cwd=hive.main)
    _commit(hive.main, "chore: move main on", fname="other")
    _git("cherry-pick", f"main..{branch}", cwd=hive.main)
    worktree.prune(hive="myrepo")
    assert not _wt(hive, "mr-10").exists()


def test_prune_keeps_a_commit_made_after_a_batch_landed(hive, fakebd):
    seat = _submit_and_approve_batch(hive, fakebd)
    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo", rm=False)
    _commit(seat, "feat: after the land", fname="later")

    worktree.prune(hive="myrepo")

    assert (seat / "later").exists()
    assert worktree._branch_exists(hive.main, "wt/batch/samefile")


@pytest.mark.parametrize("hidden_by", ["gitmodules", "config"])
def test_prune_keeps_a_submodule_change_that_git_hides(hive, fakebd, hidden_by):
    fakebd.seed("mr-10", title="t")
    work.claim(bead="mr-10", as_="", hive="myrepo")
    seat = _wt(hive, "mr-10")
    sub = seat / "sub"
    sub.mkdir()
    _git("init", "-q", cwd=sub)
    _git("config", "user.email", "human@example.com", cwd=sub)
    _git("config", "user.name", "human", cwd=sub)
    _commit(sub, "chore: init", fname="a")
    if hidden_by == "gitmodules":
        (seat / ".gitmodules").write_text(
            '[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = all\n'
        )
    else:
        _git("config", "diff.ignoreSubmodules", "all", cwd=hive.main)
    _commit(seat, "feat: the change")
    work.submit(bead="mr-10", hive="myrepo")
    fakebd.approve("mr-10")
    work.merge(bead="mr-10", hive="myrepo", rm=False, molecule=False)
    (sub / "a").write_text("not committed")

    worktree.prune(hive="myrepo")

    assert (sub / "a").exists() and (sub / "a").read_text() == "not committed"


def test_start_rejects_non_epic(hive, fakebd):
    """start refuses a leaf bead — that's `claim`'s job."""
    fakebd.seed("mr-5", title="t")
    with pytest.raises(typer.Exit):
        work.start(epic="mr-5", as_="disp/lead", hive="myrepo")


def test_start_requires_kickoff_approved(hive, fakebd):
    """start refuses an epic that planning hasn't approved (no molecule opened)."""
    fakebd.seed("mr-epic", title="e", issue_type="epic")  # no kickoff state
    with pytest.raises(typer.Exit):
        work.start(epic="mr-epic", as_="disp/lead", hive="myrepo")
    assert _mol_listed(hive, "mr-epic") == ""


def test_start_requires_coordinator_seat(hive, fakebd):
    """start refuses a developer identity — an epic is a dispatcher's seat (no molecule opened)."""
    fakebd.seed("mr-epic", title="e", issue_type="epic")
    fakebd.states["mr-epic"] = {"kickoff": "approved"}
    with pytest.raises(typer.Exit):
        work.start(epic="mr-epic", as_="dev/dev", hive="myrepo")
    assert _mol_listed(hive, "mr-epic") == ""


# ---- dispatch convention gate (assign / claim / start) ----------------------
#
# The coordinator guards refuse to route work off a MALFORMED molecule, surfacing plan.verify_epic's
# specific problem list. These tests drive verify_epic explicitly (the fakebd fixture otherwise
# neutralizes it) to prove the gate wiring on each dispatch verb, plus the BH_DEBUG override.


def _malformed(*problems):
    """A verify_epic stub returning a fixed problem list, ignoring its args."""
    return lambda *a, **k: list(problems)


def test_dispatch_gate_refuses_malformed_epic_on_claim(hive, fakebd, capsys, monkeypatch):
    """claiming a child of a malformed molecule refuses with the validator's problem list — the
    child is NOT claimed."""
    fakebd.seed("mr-1.1", title="t")  # leaf child of epic mr-1
    monkeypatch.setattr(
        plan,
        "verify_epic",
        _malformed("mr-1: no bd swarm", "mr-1.1: missing identity label 'org:'"),
    )
    with pytest.raises(typer.Exit):
        work.claim(bead="mr-1.1", as_="dev/dev", hive="myrepo")
    err = capsys.readouterr().err
    assert "no bd swarm" in err
    assert "missing identity label" in err
    assert not fakebd.did("update", "mr-1.1", "--claim")


def test_dispatch_gate_refuses_malformed_epic_on_assign(hive, fakebd, capsys, monkeypatch):
    """assign (orchestrator dispatch) refuses a child of a malformed molecule — no assignee set."""
    fakebd.seed("mr-1.1", title="t")
    monkeypatch.setattr(plan, "verify_epic", _malformed("mr-1: no bd swarm"))
    with pytest.raises(typer.Exit):
        work.assign(bead="mr-1.1", to="dev/dev", as_="disp/lead", hive="myrepo")
    assert "no bd swarm" in capsys.readouterr().err
    assert not fakebd.did("assign", "mr-1.1", "dev/dev")


def test_dispatch_gate_refuses_malformed_epic_on_start(hive, fakebd, capsys, monkeypatch):
    """start refuses a malformed epic — no molecule opened, epic not marked in_progress."""
    fakebd.seed("mr-epic", title="e", issue_type="epic")
    fakebd.states["mr-epic"] = {"kickoff": "approved"}
    monkeypatch.setattr(plan, "verify_epic", _malformed("mr-epic: no bd swarm"))
    with pytest.raises(typer.Exit):
        work.start(epic="mr-epic", as_="disp/lead", hive="myrepo")
    assert "no bd swarm" in capsys.readouterr().err
    assert _mol_listed(hive, "mr-epic") == ""
    assert fakebd.beads["mr-epic"]["status"] != "in_progress"


def test_dispatch_gate_bhdebug_overrides_on_start(hive, fakebd, capsys, monkeypatch):
    """BH_DEBUG downgrades the dispatch gate to a warning so a human can force a malformed epic
    through — start proceeds (molecule opened, epic claimed)."""
    fakebd.seed("mr-epic", title="e", issue_type="epic")
    fakebd.states["mr-epic"] = {"kickoff": "approved"}
    monkeypatch.setattr(plan, "verify_epic", _malformed("mr-epic: no bd swarm"))
    monkeypatch.setenv("BH_DEBUG", "1")
    work.start(epic="mr-epic", as_="disp/lead", hive="myrepo")
    assert _mol_listed(hive, "mr-epic") != ""
    assert fakebd.beads["mr-epic"]["status"] == "in_progress"
    assert "BH_DEBUG override" in capsys.readouterr().err


def test_dispatch_gate_passes_wellformed_and_resolves_parent(hive, fakebd, monkeypatch):
    """A well-formed molecule dispatches unchanged; the gate verifies the child's PARENT epic."""
    fakebd.seed("mr-1.1", title="t", parent="mr-1")
    seen = {}

    def _verify(epic_id, cfg, cwd):
        seen["epic"] = epic_id
        return []

    monkeypatch.setattr(plan, "verify_epic", _verify)
    work.claim(bead="mr-1.1", as_="dev/dev", hive="myrepo")
    assert seen["epic"] == "mr-1"  # resolved parent epic, not the child id
    assert fakebd.did("update", "mr-1.1", "--claim")


# ---- intake-hold: a bound external report is never claimed or assigned (bh-eo8br) --------------


def _hold(fakebd, bead, *, status="open", reason="intake-hold: external report, never work"):
    fakebd.gates.append(
        {
            "id": f"g{len(fakebd.gates)}",
            "status": status,
            "description": f"Ad-hoc gate blocking {bead}\n\nReason: {reason}",
            "await_type": "human",
        }
    )
    return fakebd.gates[-1]["id"]


def test_claim_refuses_a_held_external_report_and_takes_nothing(hive, fakebd, capsys):
    fakebd.seed("mr-7", title="imported report")
    gate = _hold(fakebd, "mr-7")

    with pytest.raises(typer.Exit):
        work.claim(bead="mr-7", as_="dev/dev", hive="myrepo")

    err = capsys.readouterr().err
    assert "mr-7 is an external report held by" in err and gate in err
    assert "never work" in err and "cannot be claimed" in err
    assert not fakebd.did("update", "mr-7", "--claim")  # no lease, no worktree


def test_assign_refuses_a_held_external_report_too(hive, fakebd, capsys):
    fakebd.seed("mr-7", title="imported report")
    _hold(fakebd, "mr-7")

    with pytest.raises(typer.Exit):
        work.assign(bead="mr-7", to="dev/dev", as_="disp/lead", hive="myrepo")

    assert "cannot be claimed" in capsys.readouterr().err
    assert not fakebd.did("assign", "mr-7", "dev/dev")


def test_the_hold_refusal_names_only_the_held_bead_and_ignores_other_gates(hive, fakebd):
    """A review gate, a resolved hold and a hold on a sibling do not stop a claim."""
    fakebd.seed("mr-7", title="ordinary work")
    fakebd.seed("mr-8", title="held report")
    _hold(fakebd, "mr-7", reason="bh:review abc1234")
    _hold(fakebd, "mr-7", status="closed")  # resolved: the report was closed through the store
    _hold(fakebd, "mr-8")
    _hold(fakebd, "mr-70")  # the match is anchored: mr-70's hold is not mr-7's

    work.claim(bead="mr-7", as_="dev/dev", hive="myrepo")

    assert fakebd.did("update", "mr-7", "--claim")


def test_a_hive_with_no_hold_pays_one_gate_read_and_claims_as_before(hive, fakebd):
    fakebd.seed("mr-7", title="ordinary work")

    work.claim(bead="mr-7", as_="dev/dev", hive="myrepo")

    assert fakebd.did("update", "mr-7", "--claim")
    assert fakebd.did("gate", "list")


def test_finish_lands_molecule_like_merge_molecule(hive, fakebd):
    """finish <epic> is the epic-only alias of `merge --molecule`: lands the assembled molecule as
    one bubble and closes the epic."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"  # finish guards issue_type == epic
    work.finish(epic="mr-1", hive="myrepo")
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-1"
    )
    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert not worktree._branch_exists(hive.main, "wt/bead/epic/mr-1")


def test_finish_one_shot_override_is_molecule_phase_and_exact_container(hive, fakebd, capsys):
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    branch = "wt/bead/epic/mr-1"
    sha = worktree._branch_sha(config.managed_repos(config.load())[0], branch)
    tree = validation_ledger.tree_of(config.managed_repos(config.load())[0], sha)

    work.finish(
        epic="mr-1",
        hive="myrepo",
        override_validation="assembled gate is unavailable",
        override_as="Alice Operator",
    )

    assert "BYPASSED validation [molecule]" in capsys.readouterr().out
    root = validation_records._validation_root(hive.main)
    [record] = (root / "bypasses").glob("*.json")
    stored = json.loads(record.read_text())
    assert stored["bead"] == "mr-1"
    assert stored["phase"] == "molecule"
    assert stored["sha"] == sha
    assert stored["tree"] == tree
    assert fakebd.beads["mr-1"]["status"] == "closed"


def test_finish_rejects_non_epic(hive, fakebd):
    """finish refuses a non-epic bead."""
    fakebd.seed("mr-5", title="t")
    with pytest.raises(typer.Exit):
        work.finish(epic="mr-5", hive="myrepo")


@pytest.mark.parametrize(("mode", "expected"), [("relaxed", 1), ("loose", 0), ("conservative", 2)])
def test_validation_mode_gates_molecule_clean_checkouts(hive, fakebd, monkeypatch, mode, expected):
    """relaxed runs exactly the assembled-mol pre-land check (1 clean_checkout); loose skips even
    that (0); conservative adds the post-land re-test (2). Asserts mode gating at the molecule
    boundary without depending on validate outcome (config validate_cmd is `true`). Molecule lands
    in every mode. Each mode lands its own copy of the worker's templated molecule (bh-gb56v)."""
    epic = "mr-1"
    _restored_two_bead_molecule(hive, fakebd, epic)  # setup ran its own validations
    seen = []  # count only the molecule-land boundary
    real_cc = worktree.clean_checkout
    monkeypatch.setattr(
        worktree,
        "clean_checkout",
        lambda entry, branch, cmd, **kw: seen.append(branch) or real_cc(entry, branch, cmd, **kw),
    )
    monkeypatch.setattr(config, "validation_mode", lambda cfg, entry, m=mode: m)
    work.merge(bead=epic, hive="myrepo", molecule=True)
    assert len(seen) == expected, f"{mode}: {seen}"
    assert fakebd.beads[epic]["status"] == "closed"


def test_validation_mode_per_point_entrypoint(hive, fakebd, monkeypatch):
    """A per-point override at work.validate.<phase> wins over validate_cmd for that boundary."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            'validate_cmd: "true"\n  validate: {molecule: "true # MOLECULE"}',
        )
    )
    seen = []
    real_cc = worktree.clean_checkout
    monkeypatch.setattr(
        worktree,
        "clean_checkout",
        lambda entry, branch, cmd, **kw: seen.append(cmd) or real_cc(entry, branch, cmd, **kw),
    )
    _land_two_bead_molecule(hive, fakebd, "mr-1")  # setup uses validate_cmd ("true")
    seen.clear()  # observe only the molecule-land boundary
    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    # relaxed default → one molecule-phase validation, using the per-point command, not validate_cmd
    assert seen == ["true # MOLECULE"]


def test_merge_molecule_revalidates_and_rolls_back_when_main_went_stale_red(hive, fakebd):
    """main advances after the molecule was cut; the combined --no-ff tree is logically red. The
    pre-land mol validation passes, but the staleness-triggered POST-land validation (relaxed mode,
    a correctness backstop) catches it and rolls main back — lossless: mol branch preserved, epic
    still open."""
    # validate_cmd: green on the container (no marker), red once main advances into the tree
    hive.cfg_path.write_text(
        CONFIG_YAML.replace('validate_cmd: "true"', 'validate_cmd: "test ! -f main_advance.txt"')
    )
    _restored_two_bead_molecule(hive, fakebd, "mr-1")

    # a concurrent commit lands directly on main AFTER the molecule forked → stale. (The bead
    # merges parked the clone on wt/bead/epic/mr-1, so check out main first or it poisons the mol.)
    _git("checkout", "-q", "main", cwd=hive.main)
    _commit(hive.main, "feat: concurrent", fname="main_advance.txt")
    advanced = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1", hive="myrepo", molecule=True)

    # rolled back to the pre-land tip (the concurrent commit), NOT the merge bubble
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == advanced
    assert _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == "feat: concurrent"
    # lossless + not finalized: mol branch intact, epic still open, slot acquired+released
    assert worktree._branch_exists(hive.main, "wt/bead/epic/mr-1")
    assert fakebd.beads["mr-1"]["status"] != "closed"
    assert fakebd.did("merge-slot", "acquire") and fakebd.did("merge-slot", "release")


def test_merge_molecule_does_not_rewrite_shared_main_on_postland_red(hive, fakebd):
    """When the integration branch is shared (pushed → has an upstream), a post-land red must NOT
    rewrite it — the land was intentional; fix forward. The bubble stays on main, epic left open."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace('validate_cmd: "true"', 'validate_cmd: "test ! -f main_advance.txt"')
    )
    _restored_two_bead_molecule(hive, fakebd, "mr-1")

    # main moves AND becomes shared (pushed → has an upstream). Check out main first: the bead
    # merges parked the clone on wt/bead/epic/mr-1.
    _git("checkout", "-q", "main", cwd=hive.main)
    _commit(hive.main, "feat: concurrent", fname="main_advance.txt")  # main moved → stale
    _git("push", "-u", "-q", "origin", "main", cwd=hive.main)  # now main has an upstream

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1", hive="myrepo", molecule=True)

    # NOT rewritten: the --no-ff bubble landed and stands on main (HEAD is the merge, not reset)
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-1"
    )
    # lossless + escalated, not finalized: epic still open, slot released
    assert fakebd.beads["mr-1"]["status"] != "closed"
    assert fakebd.did("merge-slot", "acquire") and fakebd.did("merge-slot", "release")


def test_merge_bead_conservative_rolls_back_and_bounces_on_combined_red(hive, fakebd):
    """conservative: a bead green at submit but red in COMBINATION on the mol tip is rolled back to
    the pre-merge sha and bounced to changes-requested — never closed, never left broken."""
    # submit stays green (validate_cmd "true"); only the merge-phase re-test goes red once the
    # second bead's file is on the tip — isolating the break to the combined integration tip.
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            'validate_cmd: "true"\n  validation: conservative'
            '\n  validate: {merge: "test ! -f mr-1.2.txt"}',
        )
    )
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1", title="epic")
    # first bead merges clean (its file alone keeps validate green)
    fakebd.seed("mr-1.1", title="t", parent="mr-1")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: one", fname="mr-1.1.txt")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)
    assert fakebd.beads["mr-1.1"]["status"] == "closed"

    mol_before = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()

    # second bead is individually fine but turns the mol tip red (mr-1.2.txt now present)
    fakebd.seed("mr-1.2", title="t", parent="mr-1")
    work.claim(bead="mr-1.2", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.2"), "feat: two", fname="mr-1.2.txt")
    work.submit(bead="mr-1.2", hive="myrepo")
    fakebd.approve("mr-1.2")

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.2", hive="myrepo", rm=False, molecule=False)

    # mol tip rolled back to before the bad merge; bead bounced, not closed; slot released
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == mol_before
    assert fakebd.beads["mr-1.2"]["status"] != "closed"
    assert fakebd.states.get("mr-1.2", {}).get("review") == "changes-requested"
    assert fakebd.did("merge-slot", "release")


def _rolled_back_red(hive, fakebd):
    """A bead green at submit but red in COMBINATION on the molecule tip: the merge rolls back."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            'validate_cmd: "true"\n  validation: conservative'
            '\n  validate: {merge: "test ! -f mr-1.2.txt"}',
        )
    )
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1", title="epic")
    fakebd.seed("mr-1.1", title="t", parent="mr-1")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: one", fname="mr-1.1.txt")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)
    fakebd.seed("mr-1.2", title="t", parent="mr-1")
    work.claim(bead="mr-1.2", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.2"), "feat: two", fname="mr-1.2.txt")
    work.submit(bead="mr-1.2", hive="myrepo")
    fakebd.approve("mr-1.2")
    fakebd.states["mr-1.2"]["review"] = "approved"
    fakebd.beads["mr-1.2"].setdefault("labels", []).append("review:approved")


def test_a_writer_rollback_bounces_through_set_state(hive, fakebd):
    """Row: writer, combined-state red rolled back -> `bd set-state` (unchanged)."""
    _rolled_back_red(hive, fakebd)
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.2", hive="myrepo", rm=False, molecule=False)
    assert fakebd.did("set-state", "mr-1.2", "review=changes-requested")
    assert fakebd.states["mr-1.2"]["review"] == "changes-requested"
    # the pre-bh-vx6qni.7 argv: the bounce passed no `--actor` to `bd set-state`
    bounces = [
        actor
        for actor, args in fakebd.calls
        if args[:2] == ["set-state", "mr-1.2"] and "review=changes-requested" in args
    ]
    assert bounces == [None]


def test_a_non_writer_rollback_bounces_as_a_label_swap_and_comment(
    hive, fakebd, monkeypatch, capsys
):
    """Row: open + shared non-writer, combined-state red rolled back -> label swap + comment
    event, no `bd set-state`, `review:approved` removed (bh-vx6qni.7)."""
    _rolled_back_red(hive, fakebd)
    monkeypatch.setattr(write_policy, "records_state_as_comment", lambda *_a, **_k: True)
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.2", hive="myrepo", rm=False, molecule=False)
    labels = fakebd.beads["mr-1.2"]["labels"]
    assert "review:changes-requested" in labels and "review:approved" not in labels
    assert not fakebd.did("set-state", "mr-1.2", "review=changes-requested")
    assert any(
        args[:3] == ["comments", "add", "mr-1.2"]
        and "bh:state-event review=changes-requested" in args[3]
        for _actor, args in fakebd.calls
    )
    assert "bounced the bead to changes-requested" in capsys.readouterr().err


def test_a_failed_bounce_write_warns_and_the_merge_still_fails_with_its_own_message(
    hive, fakebd, monkeypatch, capsys
):
    """Row: the state write itself fails -> the merge fails with its own message and exit code
    plus a loud warning naming the bead, saying it is still approved, giving the bounce verb."""
    _rolled_back_red(hive, fakebd)

    def refused(_main):
        raise RuntimeError("replica refused the write")

    monkeypatch.setattr(bd_cli, "state_operations", refused)
    with pytest.raises(typer.Exit) as exc:
        work.merge(bead="mr-1.2", hive="myrepo", rm=False, molecule=False)
    assert exc.value.exit_code != 0
    err = capsys.readouterr().err
    assert "is RED in combination" in err  # the merge's own failure is not replaced
    assert "⚠" in err and "mr-1.2" in err and "STILL marked approved" in err
    assert "work bounce mr-1.2" in err
    assert "bounced the bead" not in err  # the write failed: the message must not claim it
    assert "is still approved" in err
    assert fakebd.states["mr-1.2"]["review"] == "approved"


def test_a_failed_conflict_bounce_write_does_not_say_bounced(hive, fakebd, monkeypatch, capsys):
    """Row: the conflict bounce's state write fails -> the merge message says it could not
    record the bounce, the bead is still approved, and gives `bh work bounce <id>`."""
    monkeypatch.setattr(worktree, "merge_conflict_paths", lambda *_a: (["shared.txt"], ""))
    fakebd.seed("mr-9", title="t")

    def refused(_main):
        raise RuntimeError("replica refused the write")

    monkeypatch.setattr(bd_cli, "state_operations", refused)
    where, bounced = work_logic.record_merge_conflict_outcome(
        None, "wt/bead/mr-9", "main", hive.main, ["mr-9"], "merge"
    )
    assert (where, bounced) == ("shared.txt", False)
    text = work_logic.bounce_text(["mr-9"], bounced)
    assert "bounced mr-9" not in text
    assert "still approved" in text and "work bounce mr-9" in text
    assert work_logic.bounce_text(["mr-9"], True).startswith("bounced mr-9 to ")
    assert "STILL marked approved" in capsys.readouterr().err


def test_a_non_writer_finish_conflict_bounces_the_epic_as_a_label_swap(hive, fakebd, monkeypatch):
    """Row: open + shared non-writer, merge conflict for `work finish` (the molecule land goes
    through the same `record_merge_conflict`) -> label swap + comment, approved removed."""
    monkeypatch.setattr(worktree, "merge_conflict_paths", lambda *_a: (["shared.txt"], ""))
    monkeypatch.setattr(write_policy, "records_state_as_comment", lambda *_a, **_k: True)
    fakebd.seed("mr-9", title="epic")
    fakebd.beads["mr-9"]["labels"] = ["review:approved"]
    where = work_logic.record_merge_conflict(
        None, "wt/bead/epic/mr-9", "main", hive.main, ["mr-9"], "molecule land"
    )
    assert where == "shared.txt"
    assert fakebd.beads["mr-9"]["labels"] == ["review:changes-requested"]
    assert not fakebd.did("set-state", "mr-9")


def test_merge_target_aware_command_main_vs_mol(hive, fakebd, monkeypatch):
    """The per-bead merge re-test resolves `merge-main` for an ad-hoc bead → main, and the plain
    `merge` for a molecule member → wt/bead/epic/<epic>."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            'validate_cmd: "true"\n  validation: conservative'
            '\n  validate: {merge: "true # MOL", merge-main: "true # MAIN"}',
        )
    )
    seen = []
    real_cc = worktree.clean_checkout
    monkeypatch.setattr(
        worktree,
        "clean_checkout",
        lambda entry, branch, cmd, **kw: seen.append(cmd) or real_cc(entry, branch, cmd, **kw),
    )

    # ad-hoc bead (no '.') → base is main → merge-main
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    seen.clear()
    work.merge(bead="mr-10", hive="myrepo", rm=False, molecule=False)
    assert "true # MAIN" in seen and "true # MOL" not in seen

    # molecule member → base is wt/bead/epic/<epic> → plain merge
    _mol_branch(hive, "mr-2")
    fakebd.seed("mr-2", title="epic")
    fakebd.seed("mr-2.1", title="t", parent="mr-2")
    work.claim(bead="mr-2.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-2.1"), "feat: a", fname="a.txt")
    work.submit(bead="mr-2.1", hive="myrepo")
    fakebd.approve("mr-2.1")
    seen.clear()
    work.merge(bead="mr-2.1", hive="myrepo", rm=False, molecule=False)
    assert "true # MOL" in seen and "true # MAIN" not in seen


def test_merge_adhoc_main_gate_fires_in_relaxed_and_rolls_back(hive, fakebd):
    """relaxed: an ad-hoc bead → main always gets the on_main re-validation; on red an unpushed main
    is rolled back to its pre-merge sha and the bead is bounced (no conservative mode needed)."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            'validate_cmd: "true"\n  validate: {merge-main: "test ! -f mr-9.txt"}',
        )
    )
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    fakebd.seed("mr-9", title="t")
    work.claim(bead="mr-9", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-9"), "feat: nine", fname="mr-9.txt")  # submit green; merge-main red
    work.submit(bead="mr-9", hive="myrepo")
    fakebd.approve("mr-9")

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-9", hive="myrepo", rm=False, molecule=False)

    # unpushed main rolled back to pre-merge; bead bounced, not closed; slot released
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before
    assert fakebd.beads["mr-9"]["status"] != "closed"
    assert fakebd.states.get("mr-9", {}).get("review") == "changes-requested"
    assert fakebd.did("merge-slot", "release")


def test_merge_adhoc_main_gate_escalates_red_kept_on_pushed_main(hive, fakebd, monkeypatch):
    """relaxed: an ad-hoc bead → a SHARED (pushed) main that goes red is NOT rewritten — the merge
    bubble stands, is attributed and closed, and is escalated for fix-forward."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            'validate_cmd: "true"\n  validate: {merge-main: "test ! -f mr-6.txt"}',
        )
    )
    _git(
        "push", "-u", "-q", "origin", "main", cwd=hive.main
    )  # main is now shared (has an upstream)
    fakebd.seed("mr-6", title="t")
    work.claim(bead="mr-6", as_="", hive="myrepo")
    _commit(
        _wt(hive, "mr-6"), "feat: six", fname="mr-6.txt"
    )  # submit green; merge-main red on main
    work.submit(bead="mr-6", hive="myrepo")
    fakebd.approve("mr-6")
    real_checkout = worktree.clean_checkout

    def inspect_linkage(entry, branch, command, **kw):
        if kw.get("phase") == "merge":
            assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() in _linkage(
                fakebd, "mr-6"
            )
        return real_checkout(entry, branch, command, **kw)

    monkeypatch.setattr(worktree, "clean_checkout", inspect_linkage)

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-6", hive="myrepo", rm=True, molecule=False)

    # Pushed main is not rewritten: attribution and closure record code that actually landed.
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip() == "chore(merge): bead mr-6"
    )
    merge_sha = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    assert merge_sha in _linkage(fakebd, "mr-6")
    assert fakebd.beads["mr-6"]["status"] == "closed"
    assert fakebd.states.get("mr-6", {}).get("review") != "changes-requested"
    assert any(
        args[:2] == ["note", "mr-6"] and "Fix forward" in " ".join(args)
        for _actor, args in fakebd.calls
    )
    assert not _wt(hive, "mr-6").exists()
    work.merge(bead="mr-6", hive="myrepo", rm=False, molecule=False)  # already landed
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == merge_sha


def test_merge_adhoc_main_gate_skipped_under_loose(hive, fakebd, monkeypatch):
    """loose trusts submits and skips main-gate checks — an ad-hoc bead → main does NO post-merge
    re-validation (consistent with loose skipping the molecule pre-land gate)."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace('validate_cmd: "true"', 'validate_cmd: "true"\n  validation: loose')
    )
    seen = []
    real_cc = worktree.clean_checkout
    monkeypatch.setattr(
        worktree,
        "clean_checkout",
        lambda entry, branch, cmd, **kw: seen.append(branch) or real_cc(entry, branch, cmd, **kw),
    )
    fakebd.seed("mr-8", title="t")
    _take_to_approved(hive, fakebd, "mr-8")
    seen.clear()  # ignore submit's clean_checkout
    work.merge(bead="mr-8", hive="myrepo", rm=False, molecule=False)
    assert seen == []  # loose: no post-merge re-validation, even for an ad-hoc → main land
    assert fakebd.beads["mr-8"]["status"] == "closed"


def test_merge_mol_member_relaxed_runs_no_post_merge_validation(hive, fakebd, monkeypatch):
    """No regression: in relaxed, a bead merging into its container gets NO post-merge re-test
    (on_main is false for a mol target); the mol→main land is its backstop."""
    seen = []
    real_cc = worktree.clean_checkout
    monkeypatch.setattr(
        worktree,
        "clean_checkout",
        lambda entry, branch, cmd, **kw: seen.append(branch) or real_cc(entry, branch, cmd, **kw),
    )
    _mol_branch(hive, "mr-7")
    fakebd.seed("mr-7", title="epic")
    fakebd.seed("mr-7.1", title="t", parent="mr-7")
    work.claim(bead="mr-7.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-7.1"), "feat: x", fname="x.txt")
    work.submit(bead="mr-7.1", hive="myrepo")
    fakebd.approve("mr-7.1")
    seen.clear()  # ignore submit's clean_checkout
    work.merge(bead="mr-7.1", hive="myrepo", rm=False, molecule=False)
    assert seen == []  # a bead → wt/bead/epic/<epic> in relaxed does no post-merge re-validation
    assert fakebd.beads["mr-7.1"]["status"] == "closed"


def test_merge_molecule_refuses_open_child(hive, fakebd):
    """An incomplete molecule (a child still open) is refused before any merge — never drops work:
    main untouched, epic still open, molecule branch intact, no slot acquired."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1", title="epic")
    fakebd.seed("mr-1.1", title="t", parent="mr-1", status="closed")
    fakebd.seed("mr-1.2", title="t", parent="mr-1")  # still open
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1", hive="myrepo", molecule=True)

    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before
    assert fakebd.beads["mr-1"]["status"] != "closed"
    assert worktree._branch_exists(hive.main, "wt/bead/epic/mr-1")
    assert not fakebd.did("merge-slot", "acquire")


def test_merge_molecule_lands_and_auto_closes_adopted_origin_report(hive, fakebd):
    """Regression: an adopted origin report linked child-of the epic is
    PROVENANCE, not molecule work. It must NOT gate the land while still open, and it auto-closes
    WITH the molecule — so a report->promote->adopt->file->finish loop can actually land."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    # An open origin report hangs off the epic as an adopted-provenance child (still open on land).
    fakebd.seed("mr-1.rpt", title="origin report", parent="mr-1", labels=["intake:promoted"])
    assert fakebd.beads["mr-1.rpt"]["status"] == "open"

    work.merge(bead="mr-1", hive="myrepo", molecule=True)  # must NOT be refused by the open report

    # the molecule landed and the epic closed despite the still-open report at check time
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-1"
    )
    assert fakebd.beads["mr-1"]["status"] == "closed"
    # the origin report auto-closed on land (rides the epic to completion — the jf5k/jey0 intent)
    assert fakebd.beads["mr-1.rpt"]["status"] == "closed"
    assert fakebd.did("close", "mr-1.rpt", "--reason", "adopted epic mr-1 landed")


# ---- bh-l1m3p: origin: is provenance; binding + intake: disposition carry the role -------------


@pytest.mark.parametrize(
    "labels",
    [
        ["intake:accepted", "origin:report"],  # accepted in place: the report IS the work
        ["origin:backfill", "source:planning"],  # backfill D1: provenance, work
    ],
)
def test_merge_molecule_refuses_open_work_child_whatever_its_origin(hive, fakebd, capsys, labels):
    """An OPEN work child blocks the land even when it carries an `origin:` label: before
    bh-l1m3p the completeness guard read `origin:` as "adopted report" and let the molecule land
    without that work, then plain-closed it as provenance."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.seed("mr-1.acc", title="accepted report", parent="mr-1", labels=labels)
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1", hive="myrepo", molecule=True)

    assert "open child issue(s): mr-1.acc" in capsys.readouterr().err
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before
    assert fakebd.beads["mr-1.acc"]["status"] == "open"
    assert fakebd.beads["mr-1"]["status"] != "closed"


def test_merge_molecule_open_tracking_report_child_does_not_gate_the_land(hive, fakebd):
    """A bound report that tracks separate work (`accept --work`: intake:accepted + binding) is a
    report, not work, even hung child-of the epic: it never gates the land and is never
    plain-closed by it (bh-p28yo)."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.seed(
        "mr-1.trk",
        title="tracking report",
        parent="mr-1",
        labels=["intake:accepted", "origin:github"],
        metadata={"intake.source": "{}"},
    )

    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert fakebd.beads["mr-1.trk"]["status"] == "open"


@pytest.mark.parametrize(
    ("labels", "valid"),
    [
        (["intake:accepted", "origin:report"], True),  # bh-c5nhv: accepted in place is a child
        (["origin:backfill", "source:planning"], True),  # backfill D1
        (["intake:promoted", "origin:report"], False),  # adopted report: never a work child
    ],
)
def test_epic_history_policy_classifies_child_by_role_not_origin(
    hive, fakebd, capsys, labels, valid
):
    """bh-c5nhv: a merged child that is an intake report accepted in place (it keeps
    `origin:report`) is a direct work child, so its bead bubble is accounted for. Only a report
    role (here `intake:promoted`) drops it, and then the bubble names a non-child."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1.1"]["labels"] = [*fakebd.beads["mr-1.1"].get("labels", []), *labels]
    capsys.readouterr()

    work.show(bead="mr-1", view=["log"], json_out=True, hive="myrepo")

    policy = json.loads(capsys.readouterr().out)["history_policy"]
    assert policy["valid"] is valid, policy["errors"]
    if not valid:
        assert any("names non-child mr-1.1" in error for error in policy["errors"])


def test_merge_molecule_never_plain_closes_a_bound_adopted_report(hive, fakebd, capsys):
    """bh-p28yo: a BOUND report (intake.source) hanging child-of the epic is not closed by the
    landing's plain `bd close` (that would skip the held close, reply and issue close); an
    unbound sibling still is. The bound report stays open and the operator is warned."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.seed("mr-1.rpt", title="native", parent="mr-1", labels=["intake:promoted"])
    fakebd.seed(
        "mr-1.bnd",
        title="bound",
        parent="mr-1",
        labels=["intake:promoted"],
        metadata={"intake.source": "{}"},
    )

    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert fakebd.beads["mr-1.rpt"]["status"] == "closed"
    assert fakebd.beads["mr-1.bnd"]["status"] == "open"
    assert not fakebd.did("close", "mr-1.bnd", "--reason", "adopted epic mr-1 landed")
    assert "mr-1.bnd is bound to an external issue" in capsys.readouterr().err


# ---- resume ----------------------------------------------------------------


def test_resume_reprovisions_after_worktree_removed(hive, fakebd):
    fakebd.seed("mr-6", title="t")
    work.claim(bead="mr-6", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-6"), "feat: x")
    work.submit(bead="mr-6", hive="myrepo")
    # review came back rejected; the worktree directory was reclaimed
    fakebd.states["mr-6"]["review"] = "changes-requested"
    _git("worktree", "remove", "--force", str(_wt(hive, "mr-6")), cwd=hive.main)
    assert not _wt(hive, "mr-6").exists()

    work.resume(bead="mr-6", as_="", hive="myrepo")
    wt = _wt(hive, "mr-6")
    assert wt.exists()
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).stdout.strip() == "wt/bead/issue/mr-6"


def test_resume_pulls_state_first(hive, fakebd):
    """bh-dw3e.6: `resume` pulls the hive's Dolt state before acting, so bounce feedback
    recorded from another host is seen."""
    fakebd.seed("mr-6", title="t")
    work.claim(bead="mr-6", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-6"), "feat: x")
    work.submit(bead="mr-6", hive="myrepo")
    fakebd.bounce("mr-6")
    fakebd.calls.clear()

    work.resume(bead="mr-6", as_="", hive="myrepo")

    assert fakebd.did("dolt", "pull")


# ---- state push/pull graceful degradation (bh-dw3e.6) ----------------------
#
# `Engine.push_state`/`pull_state` wiring must never turn a solo/no-remote hive (or a flaky
# remote) into a blocked `bh work` verb — the local DB mutation these verbs exist for has
# already happened by the time push/pull runs. Failures are surfaced (never silently swallowed)
# as a warning, not raised.


def test_claim_tolerates_no_remote_configured(hive, fakebd, capsys):
    """A hive with no Dolt remote is a normal single-host setup: `bd dolt pull` errors 'no
    remote' there (see real `bd`'s message), and claim proceeds without even a warning."""
    fakebd.dolt_pull_rc = 1
    fakebd.dolt_pull_err = "Error: fetch from origin/main: Error 1105: no remote"
    fakebd.seed("mr-30", title="t")

    work.claim(bead="mr-30", as_="", hive="myrepo")

    assert fakebd.beads["mr-30"]["status"] == "in_progress"  # claim still succeeds
    assert "pull failed" not in capsys.readouterr().err  # no-remote is not warning-worthy noise


def test_claim_warns_but_proceeds_on_real_pull_failure(hive, fakebd, capsys):
    """A genuine pull failure (not just 'no remote') is surfaced as a warning — never silently
    swallowed — but still does not block claim; a flaky remote must not wedge the lifecycle."""
    fakebd.dolt_pull_rc = 1
    fakebd.dolt_pull_err = "Error: fetch from origin/main: connection refused"
    fakebd.seed("mr-31", title="t")

    work.claim(bead="mr-31", as_="", hive="myrepo")

    assert fakebd.beads["mr-31"]["status"] == "in_progress"  # claim still succeeds
    err = capsys.readouterr().err
    assert "state pull failed" in err
    assert "connection refused" in err


def test_resume_tolerates_no_remote_configured(hive, fakebd, capsys):
    fakebd.seed("mr-32", title="t")
    work.claim(bead="mr-32", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-32"), "feat: x")
    work.submit(bead="mr-32", hive="myrepo")
    fakebd.bounce("mr-32")
    fakebd.dolt_pull_rc = 1
    fakebd.dolt_pull_err = "Error: fetch from origin/main: Error 1105: no remote"

    work.resume(bead="mr-32", as_="", hive="myrepo")

    assert "pull failed" not in capsys.readouterr().err


def test_assign_warns_but_proceeds_on_push_failure(hive, fakebd, capsys):
    """A push failure after assign's local mutation is surfaced, not raised — the assignment is
    already durable in the local DB, so a flaky remote should not undo/block it."""
    fakebd.dolt_push_rc = 1
    fakebd.dolt_push_err = "Error: push to origin: connection refused"
    fakebd.seed("mr-33", title="t")

    work.assign(bead="mr-33", to="dev/carol", as_="disp/lead", hive="myrepo")

    assert fakebd.beads["mr-33"]["assignee"] == "dev/carol"  # local mutation still lands
    err = capsys.readouterr().err
    assert "state push failed" in err
    assert "connection refused" in err


def _background_state_push(hive, monkeypatch):
    """Opt the hive into `work.state_push: background` and record spawns instead of forking."""
    from beadhive import state_push

    hive.cfg_path.write_text(CONFIG_YAML.replace("work:\n", "work:\n  state_push: background\n", 1))
    spawned = []

    def spawn(main, actor, message, **_kwargs):
        spawned.append((Path(main), actor, message))
        return hive.root / "state-push.log"

    monkeypatch.setattr(state_push, "spawn", spawn)
    return spawned


def test_assign_hands_the_state_push_to_a_background_child_when_configured(
    hive, fakebd, monkeypatch, capsys
):
    """`work.state_push: background` (bh-ez4hp4): assign never runs `bd dolt push` inline (its
    pre-push fsck is minutes on a large store); it starts the coalescing child and moves on."""
    spawned = _background_state_push(hive, monkeypatch)
    fakebd.seed("mr-35", title="t")

    work.assign(bead="mr-35", to="dev/carol", as_="disp/lead", hive="myrepo")

    assert fakebd.beads["mr-35"]["assignee"] == "dev/carol"
    assert fakebd.did("dolt", "commit", "assign mr-35 -> dev/carol")  # committed inline
    assert not fakebd.did("dolt", "push")
    assert spawned == [(hive.main, "disp/lead", "assign mr-35 -> dev/carol")]
    assert "push continues in the background" in capsys.readouterr().out


def test_assign_pushes_inline_when_the_background_child_cannot_start(
    hive, fakebd, monkeypatch, capsys
):
    """A spawn failure never fails a verb whose mutation already landed: warn, push inline."""
    from beadhive import state_push

    _background_state_push(hive, monkeypatch)

    def broken(*_a, **_k):
        raise FileNotFoundError(2, "No such file or directory", "/proc/bh-nope/logs")

    monkeypatch.setattr(state_push, "spawn", broken)
    fakebd.seed("mr-38", title="t")

    work.assign(bead="mr-38", to="dev/carol", as_="disp/lead", hive="myrepo")

    assert fakebd.beads["mr-38"]["assignee"] == "dev/carol"
    assert fakebd.did("dolt", "push")
    assert "background state push could not start" in capsys.readouterr().err


def test_submit_pushes_inline_when_the_background_child_cannot_start(
    hive, fakebd, monkeypatch, capsys
):
    from beadhive import state_push

    fakebd.seed("mr-39", title="t")
    work.claim(bead="mr-39", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-39"), "feat: x")
    _background_state_push(hive, monkeypatch)
    monkeypatch.setattr(state_push, "spawn", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))

    work.submit(bead="mr-39", hive="myrepo")

    assert fakebd.states["mr-39"]["review"] == "pending"
    assert fakebd.did("dolt", "push")
    assert "background state push could not start" in capsys.readouterr().err


def test_submit_hands_the_state_push_to_a_background_child_when_configured(
    hive, fakebd, monkeypatch
):
    fakebd.seed("mr-36", title="t")
    work.claim(bead="mr-36", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-36"), "feat: x")
    spawned = _background_state_push(hive, monkeypatch)

    work.submit(bead="mr-36", hive="myrepo")

    assert fakebd.states["mr-36"]["review"] == "pending"
    assert not fakebd.did("dolt", "push")
    assert [message.split(" @ ")[0] for _main, _actor, message in spawned] == ["submit mr-36"]


def test_assign_pushes_inline_by_default(hive, fakebd, monkeypatch):
    from beadhive import state_push

    monkeypatch.setattr(state_push, "spawn", lambda *a: pytest.fail("sync must not spawn"))
    fakebd.seed("mr-37", title="t")

    work.assign(bead="mr-37", to="dev/carol", as_="disp/lead", hive="myrepo")

    assert fakebd.did("dolt", "push")


def test_submit_warns_but_proceeds_on_push_failure(hive, fakebd, capsys):
    fakebd.dolt_push_rc = 1
    fakebd.dolt_push_err = "Error: push to origin: connection refused"
    fakebd.seed("mr-34", title="t")
    work.claim(bead="mr-34", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-34"), "feat: x")

    work.submit(bead="mr-34", hive="myrepo")

    assert fakebd.states["mr-34"]["review"] == "pending"  # local state flip still lands
    err = capsys.readouterr().err
    assert "state push failed" in err


# ---- abandon ---------------------------------------------------------------


def test_abandon_rm_removes_worktree(hive, fakebd, monkeypatch):
    fakebd.seed("mr-7", title="t")
    work.claim(bead="mr-7", as_="", hive="myrepo")
    assert _wt(hive, "mr-7").exists()
    with pytest.raises(typer.Exit):
        work.abandon(bead="mr-7", hive="myrepo", rm=True)
    assert _wt(hive, "mr-7").exists()
    holder = fakebd.beads["mr-7"]["assignee"]
    monkeypatch.setenv("BH_DEV", holder)
    work.abandon(bead="mr-7", hive="myrepo", rm=False)
    work.abandon(bead="mr-7", hive="myrepo", rm=True)
    assert not _wt(hive, "mr-7").exists()
    assert fakebd.states["mr-7"]["review"] == "abandoned"
    assert fakebd.beads["mr-7"]["assignee"] == ""


# abandon's re-verified release (bh-0mckw) is core policy now: see
# packages/beadhive-core/tests/test_core_lifecycle_policy.py (bh-sy36q.1).


# ---- lifecycle transitions (assigned / claimed / abandoned) -----------------
#
# Complete the ws.work.bead.transitions counter: assign/claim/abandon were the holes (merged /
# molecule_landed / review_pending already fired). With otel on (mocked meter) each verb bumps the
# counter with its transition value; off, the verbs run unchanged and create no instrument.


def test_assign_claim_abandon_emit_lifecycle_transitions(hive, fakebd, monkeypatch):
    meter = MagicMock(name="meter")
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(otel, "get_tracer", lambda *a, **k: MagicMock())
    monkeypatch.setattr(otel, "get_meter", lambda *a, **k: meter)
    otel._instruments.clear()

    fakebd.seed("mr-20", title="t")
    work.assign(bead="mr-20", to="dev/carol", as_="disp/lead", hive="myrepo")
    work.claim(bead="mr-20", as_="dev/carol", hive="myrepo")
    monkeypatch.setenv("BH_DEV", "dev/carol")
    work.abandon(bead="mr-20", hive="myrepo", rm=False)

    # All counters share one mocked instrument, so filter the bead transitions out of the
    # interleaved worktree-event adds by their transition key (the bead id is no longer a metric
    # attr — it rides the verb span via set_bead).
    adds = meter.create_counter.return_value.add.call_args_list
    transitions = [
        c.args[1]["bh.bead.transition"] for c in adds if "bh.bead.transition" in c.args[1]
    ]
    assert transitions == ["assigned", "claimed", "abandoned"]
    assert not any("bh.bead" in c.args[1] for c in adds)  # bead id never on a metric point
    otel._instruments.clear()  # don't leak mocked instruments into later tests


def test_lifecycle_transitions_are_noop_when_otel_off(hive, fakebd, monkeypatch):
    # Default/off path: the verbs run unchanged and cache no instrument (zero-cost no-op).
    otel._instruments.clear()
    fakebd.seed("mr-21", title="t")
    work.assign(bead="mr-21", to="dev/carol", as_="disp/lead", hive="myrepo")
    work.claim(bead="mr-21", as_="dev/carol", hive="myrepo")
    monkeypatch.setenv("BH_DEV", "dev/carol")
    work.abandon(bead="mr-21", hive="myrepo", rm=False)
    assert fakebd.beads["mr-21"]["status"] == "open"  # abandon reopened it — behavior intact
    assert otel._instruments == {}  # nothing cached on the off-path


# ---- worktree lifecycle events (ws.worktree.events) -------------------------
#
# create (worktree.add → _do_add chokepoint) / remove / prune each emit a ws.worktree.events
# counter tagged op + outcome + bh.hive/bh.worktree; off, they emit nothing. The ephemeral verify-
# clean-checkout worktrees (not a seat) are excluded.


def test_worktree_create_remove_prune_emit_events_when_on(hive, fakebd, monkeypatch):
    events = []
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(
        otel,
        "record_worktree_event",
        lambda op, outcome="ok", attrs=None: events.append((op, attrs)),
    )

    worktree.add(hive="myrepo", bead="wt-1")
    worktree.remove("myrepo", "wt-1", force=True)
    worktree.add(hive="myrepo", bead="wt-2")
    # Seed wt-2 as a closed bead so the classifier marks it SAFE (closed + merged at
    # main's tip + clean working tree) and prune removes it with a telemetry event.
    fakebd.seed("wt-2", status="closed")
    worktree.prune(hive="myrepo")

    assert [op for op, _ in events] == ["create", "remove", "create", "prune"]
    assert all(a.get("bh.hive") == "mr" for _, a in events)  # hive tagged on every event
    assert events[0][1]["bh.worktree"] == "wt-1"  # create tags the leaf
    assert events[1][1]["bh.worktree"] == "wt-1"  # remove tags the leaf
    assert events[3][1]["bh.worktree"] == "wt-2"  # prune tags the leaf


def test_worktree_events_are_noop_when_otel_off(hive, fakebd, monkeypatch):
    monkeypatch.setattr(
        otel, "record_worktree_event", MagicMock(side_effect=AssertionError("no event when off"))
    )
    # Off by default: the create/remove/prune seams must never reach the emitter.
    worktree.add(hive="myrepo", bead="wt-3")
    worktree.remove("myrepo", "wt-3", force=True)
    worktree.prune(hive="myrepo")  # reached here → off-path emitted nothing


def test_record_wt_event_excludes_verify_leaf(monkeypatch):
    monkeypatch.setattr(otel, "_initialized", True)
    calls = []
    monkeypatch.setattr(otel, "record_worktree_event", lambda *a, **k: calls.append((a, k)))
    worktree._record_wt_event("prune", hive="mr", leaf="verify-ag-1")
    assert calls == []  # ephemeral verify- clean-checkout worktree is not a seat → no event
    worktree._record_wt_event("prune", hive="mr", leaf="ag-1")
    assert len(calls) == 1  # a real seat emits


def test_record_wt_event_never_raises_on_emitter_failure(monkeypatch):
    # Best-effort: a telemetry failure must never propagate out and block the worktree op.
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(
        otel, "record_worktree_event", MagicMock(side_effect=RuntimeError("exporter down"))
    )
    worktree._record_wt_event("create", hive="mr", leaf="ag-1")  # must not raise


# ---- worktree op duration + real error outcomes (hqfy.3) -------------------


def test_worktree_create_remove_prune_emit_op_duration_when_on(hive, fakebd, monkeypatch):
    """create/remove/prune each emit ws.worktree.op.duration tagged op + outcome=ok + bh.hive."""
    durations = []
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(
        otel, "record_worktree_op_duration", lambda seconds, attrs=None: durations.append(attrs)
    )

    worktree.add(hive="myrepo", bead="wt-1")
    worktree.remove("myrepo", "wt-1", force=True)
    worktree.add(hive="myrepo", bead="wt-2")
    # Seed wt-2 as closed so it classifies SAFE and prune emits a duration record.
    fakebd.seed("wt-2", status="closed")
    worktree.prune(hive="myrepo")

    assert [a["bh.worktree.op"] for a in durations] == ["create", "remove", "create", "prune"]
    assert all(a["bh.worktree.outcome"] == "ok" for a in durations)
    assert all(a.get("bh.hive") == "mr" for a in durations)
    assert durations[0]["bh.worktree"] == "wt-1"  # leaf tagged like the events counter


def test_worktree_op_duration_noop_when_off(hive, fakebd, monkeypatch):
    monkeypatch.setattr(
        otel,
        "record_worktree_op_duration",
        MagicMock(side_effect=AssertionError("no duration when off")),
    )
    worktree.add(hive="myrepo", bead="wt-3")  # off by default → the seam never reaches the emitter
    worktree.remove("myrepo", "wt-3", force=True)
    worktree.prune(hive="myrepo")


def test_worktree_create_failure_records_error_then_reraises(hive, fakebd, monkeypatch):
    """The always-ok gap closed: a failing `git worktree add` records the events counter AND the
    op.duration histogram with outcome=error BEFORE re-raising (previously it emitted nothing)."""
    events, durations = [], []
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(
        otel,
        "record_worktree_event",
        lambda op, outcome="ok", attrs=None: events.append((op, outcome, attrs)),
    )
    monkeypatch.setattr(
        otel, "record_worktree_op_duration", lambda seconds, attrs=None: durations.append(attrs)
    )
    real = worktree._run_git

    def fake(args, **kw):
        if "worktree" in args and "add" in args:
            return _CP(1, "", "boom")  # force the create subprocess to fail
        return real(args, **kw)

    monkeypatch.setattr(worktree, "_run_git", fake)

    with pytest.raises(typer.Exit):
        worktree.add(hive="myrepo", bead="wt-err")

    assert events == [("create", "error", {"bh.hive": "mr", "bh.worktree": "wt-err"})]
    assert durations == [
        {
            "bh.worktree.op": "create",
            "bh.worktree.outcome": "error",
            "bh.hive": "mr",
            "bh.worktree": "wt-err",
        }
    ]


def test_record_wt_op_duration_excludes_verify_leaf(monkeypatch):
    monkeypatch.setattr(otel, "_initialized", True)
    calls = []
    monkeypatch.setattr(otel, "record_worktree_op_duration", lambda *a, **k: calls.append((a, k)))
    worktree._record_wt_op_duration("create", 0.1, hive="mr", leaf="verify-ag-1")
    assert calls == []  # ephemeral verify- clean-checkout worktree is not a seat → no duration
    worktree._record_wt_op_duration("create", 0.1, hive="mr", leaf="ag-1")
    assert len(calls) == 1


def test_record_wt_op_duration_never_raises_on_emitter_failure(monkeypatch):
    monkeypatch.setattr(otel, "_initialized", True)
    monkeypatch.setattr(
        otel,
        "record_worktree_op_duration",
        MagicMock(side_effect=RuntimeError("exporter down")),
    )
    worktree._record_wt_op_duration("create", 0.1, hive="mr", leaf="ag-1")  # must not raise


# ---- worktree path/rm --bead (Fix 2) ---------------------------------------


def test_worktree_path_and_rm_accept_bead(hive, fakebd, capsys):
    from beadhive import cli

    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    wt = _wt(hive, "mr-1")

    cli.wt_path(ref="", bead="mr-1", hive="myrepo")  # resolve by --bead
    assert str(wt) in capsys.readouterr().out

    with pytest.raises(typer.Exit):  # neither ref nor --bead
        cli.wt_path(ref="", bead="", hive="myrepo")

    cli.wt_rm(ref="", bead="mr-1", hive="myrepo", force=True)  # remove by --bead
    assert not wt.exists()


# ---- union conflict resolution tier ----------------------------------------
#
# Two beads each write different content to the same whitelisted file from an empty base.
# The second bead's plain merge AND its rebase-retry both conflict — the union tier then
# resolves it by keeping both sides, and the success message surfaces how="union".
# Without union_globs configured, the same real-conflict scenario fails cleanly (unchanged
# behavior exercised by the existing divergent-conflict test above).


def test_merge_via_union_tier_when_configured(hive, fakebd, capsys):
    """With union_globs matching the conflicted file, the second bead lands via the union tier:
    both beads' content is present, the bead is closed, and the success message mentions union."""
    hive.cfg_path.write_text(CONFIG_YAML_WITH_UNION)
    # seed an empty notes.txt on the integration branch so both beads start from the same base
    (hive.main / "notes.txt").write_text("")
    _git("add", "-A", cwd=hive.main)
    _git("commit", "-qm", "chore: add notes.txt", cwd=hive.main)
    fakebd.seed("mr-40", title="t")
    fakebd.seed("mr-41", title="t")
    work.claim(bead="mr-40", as_="", hive="myrepo")
    work.claim(bead="mr-41", as_="", hive="myrepo")
    # each bead writes a different line to notes.txt from an empty base → add-add conflict
    _set_line(_wt(hive, "mr-40"), "noteA\n", fname="notes.txt")
    _set_line(_wt(hive, "mr-41"), "noteB\n", fname="notes.txt")
    work.submit(bead="mr-40", hive="myrepo")
    fakebd.approve("mr-40")
    work.submit(bead="mr-41", hive="myrepo")
    fakebd.approve("mr-41")

    work.merge(bead="mr-40", hive="myrepo", rm=False, molecule=False)
    capsys.readouterr()  # drain mr-40 output
    work.merge(bead="mr-41", hive="myrepo", rm=False, molecule=False)

    out = capsys.readouterr().out
    content = (hive.main / "notes.txt").read_text()
    assert "noteA" in content  # first bead's content preserved
    assert "noteB" in content  # second bead's content landed via union
    assert "union" in out  # success message reflects how="union"
    assert fakebd.beads["mr-41"]["status"] == "closed"
    assert fakebd.did("merge-slot", "release")


def test_merge_no_union_note_when_clean(hive, fakebd, capsys):
    """Without union_globs configured, a clean merge emits no union note in the output."""
    fakebd.seed("mr-42", title="t")
    _take_to_approved(hive, fakebd, "mr-42")
    capsys.readouterr()
    work.merge(bead="mr-42", hive="myrepo", rm=False, molecule=False)
    out = capsys.readouterr().out
    assert "union" not in out
    assert "merged mr-42" in out


# ---- work groups (batch mechanics) -----------------------------------------
#
# A batch = several beads sharing a `batch:<group>` label, handled by ONE agent in ONE shared
# `wt/batch/<group>` worktree, validated + merged ONCE as a single --no-ff bubble (per-bead
# commits preserved inside). `--group <ids>` reads the members' existing labels (8v8.1 data
# model) to resolve the group name. Single-bead behaviour (everything above) stays the default.


def _batch_wt(hive, group):
    """The shared batch worktree dir for a group. The leaf carries a `batch-` prefix so the batch
    worktree never collides with a bead worktree sharing the group name — notably the epic seat
    wt/bead/epic/<epic> in collapsed mode."""
    return hive.wts / "github" / "myorg" / "myrepo" / ("batch-" + registry.sanitize(group))


def test_claim_group_provisions_one_shared_worktree_and_claims_all(hive, fakebd):
    """Group claim provisions the single wt/batch/<group> worktree (one identity), claims every
    member, and creates NO per-bead worktrees — one agent owns the whole batch."""
    fakebd.seed("mr-1.1", title="a", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", labels=["batch:samefile"])

    work.claim(bead="", as_="dev/group", group="mr-1.1,mr-1.2", hive="myrepo")

    wt = _batch_wt(hive, "samefile")
    assert wt.exists()
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).stdout.strip() == "wt/batch/samefile"
    assert _cfg_get(wt, "user.name") == "dev/group"  # one shared identity for the group
    # every member claimed by the one actor → in_progress
    assert fakebd.beads["mr-1.1"]["status"] == "in_progress"
    assert fakebd.beads["mr-1.2"]["status"] == "in_progress"
    assert ("dev/group", ["update", "mr-1.1", "--claim"]) in fakebd.calls
    assert ("dev/group", ["update", "mr-1.2", "--claim"]) in fakebd.calls
    # opt-in: NO per-bead worktrees were created (the whole point of batching)
    assert not _wt_of(hive, "mr-1.1").exists()
    assert not _wt_of(hive, "mr-1.2").exists()


def test_claim_group_refuses_member_without_batch_label(hive, fakebd):
    """A member lacking a batch:<group> label isn't a runnable unit — refuse before provisioning."""
    fakebd.seed("mr-1.1", title="a", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b")  # no batch label
    with pytest.raises(typer.Exit):
        work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")
    assert not _batch_wt(hive, "samefile").exists()  # refused before any worktree
    assert not fakebd.did("update", "mr-1.1", "--claim")  # no member claimed


def test_claim_group_refuses_mixed_groups(hive, fakebd):
    """Members spanning two batch groups can't share one worktree — refuse."""
    fakebd.seed("mr-1.1", title="a", labels=["batch:alpha"])
    fakebd.seed("mr-1.2", title="b", labels=["batch:beta"])
    with pytest.raises(typer.Exit):
        work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")


def test_claim_group_synthesizes_labels_for_unlabeled_siblings(hive, fakebd):
    """bh-n5z3.5: claim --group over members with NO batch label that share exactly one parent
    epic synthesizes batch:<epic> (via synthesize_batch_labels) and proceeds — a scheduler-forced
    collapsed group is claimable without the operator self-labelling first."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1")  # no batch label
    fakebd.seed("mr-1.2", title="b", parent="mr-1")

    work.claim(bead="", as_="dev/group", group="mr-1.1,mr-1.2", hive="myrepo")

    assert fakebd.did("label", "add", "mr-1.1", "batch:mr-1")  # label synthesized from the parent
    assert fakebd.did("label", "add", "mr-1.2", "batch:mr-1")
    assert _batch_wt(hive, "mr-1").exists()  # wt/batch/mr-1 provisioned
    assert fakebd.beads["mr-1.1"]["status"] == "in_progress"
    assert fakebd.beads["mr-1.2"]["status"] == "in_progress"


def test_claim_group_refuses_unlabeled_members_across_parents(hive, fakebd):
    """Unlabeled members spanning DIFFERENT parent epics aren't a runnable unit — no single epic to
    synthesize a batch label from, so resolve_group still refuses (bh-n5z3.5)."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1")  # no batch label, parent mr-1
    fakebd.seed("mr-2.1", title="b", parent="mr-2")  # no batch label, parent mr-2
    with pytest.raises(typer.Exit):
        work.claim(bead="", as_="dev/group", group="mr-1.1,mr-2.1", hive="myrepo")
    assert not fakebd.did("update", "mr-1.1", "--claim")  # refused before claiming


def test_claim_refuses_bead_and_group_together(hive, fakebd):
    fakebd.seed("mr-1.1", title="a", labels=["batch:samefile"])
    with pytest.raises(typer.Exit):
        work.claim(bead="mr-1.1", as_="", group="mr-1.1", hive="myrepo")


def test_claim_collapse_synthesizes_batch_label_on_unbatched_children(hive, fakebd):
    """Collapsed claim of an epic whose ready children carry NO planner-authored batch: label:
    the pre-step stamps a synthetic batch:<epic> on each, making resolve_group's precondition
    true, so claim_group then succeeds — one shared wt/batch/<epic> worktree, all claimed."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1")  # no batch label (un-batched by the planner)
    fakebd.seed("mr-1.2", title="b", parent="mr-1")

    work.claim(bead="", as_="dev/group", collapse="mr-1", hive="myrepo")

    # synthetic label stamped on every ready child, additively (nothing removed)
    assert "batch:mr-1" in fakebd.beads["mr-1.1"]["labels"]
    assert "batch:mr-1" in fakebd.beads["mr-1.2"]["labels"]
    assert fakebd.did("label", "add", "mr-1.1", "batch:mr-1")
    # claim_group succeeded afterward: one shared worktree, every member claimed by the one actor
    wt = _batch_wt(hive, "mr-1")
    assert wt.exists()
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).stdout.strip() == "wt/batch/mr-1"
    assert fakebd.beads["mr-1.1"]["status"] == "in_progress"
    assert fakebd.beads["mr-1.2"]["status"] == "in_progress"
    assert not _wt_of(hive, "mr-1.1").exists()  # collapsed: no per-bead worktrees


def test_ready_children_excludes_a_detached_dotted_prefix_match(monkeypatch, tmp_path):
    """Collapsed batches are built only from parent-edge members, not bd's wider id-prefix rows."""
    rows = [
        {"id": "mr-1.1", "parent": "mr-1", "status": "open"},
        {"id": "mr-1.2", "parent": "mr-other", "status": "open"},
    ]
    monkeypatch.setattr(
        bd_mod,
        "_run",
        lambda *_args, **_kwargs: _CP(0, json.dumps(rows), ""),
    )

    assert work_group.ready_children("mr-1", tmp_path) == ["mr-1.1"]


def test_claim_collapse_lands_commits_on_batch_worktree_not_coordinator_seat(hive, fakebd):
    """Regression: with the coordinator SEAT worktree already provisioned on
    wt/bead/epic/<epic>, a collapsed claim must give the group its OWN wt/batch/<epic> worktree in
    a DISTINCT dir — not silently reuse the seat dir (they share the bare-<epic> leaf). A commit in
    the batch worktree must land on wt/batch/<epic>, leaving the seat branch untouched."""
    fakebd.seed("mr-1", title="e", issue_type="epic")
    fakebd.states["mr-1"] = {"kickoff": "approved"}
    fakebd.seed("mr-1.1", title="a", parent="mr-1")  # un-batched ready children
    fakebd.seed("mr-1.2", title="b", parent="mr-1")

    # coordinator takes the epic seat FIRST — its worktree occupies leaf `mr-1`
    work.start(epic="mr-1", as_="disp/lead", hive="myrepo")
    seat = worktree.locate(config.load(), "myrepo", "mr-1", kind="epic")[2]
    assert seat.exists()
    seat_tip_before = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()

    # collapsed claim from the same context: must NOT reuse the seat dir/branch
    work.claim(bead="", as_="dev/group", collapse="mr-1", hive="myrepo")

    batch_wt = _batch_wt(hive, "mr-1")
    assert batch_wt.exists()
    assert batch_wt.resolve() != seat.resolve()  # a distinct directory, not the seat
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=batch_wt).stdout.strip() == "wt/batch/mr-1"
    # the seat is untouched: still on its own branch, still its own dir
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=seat).stdout.strip() == "wt/bead/epic/mr-1"

    # a commit in the batch worktree lands on wt/batch/mr-1 — NOT the coordinator seat branch
    _commit(batch_wt, "feat: mr-1.1 work", fname="a.txt")
    assert (
        _git("log", "-1", "--format=%s", cwd=batch_wt).stdout.strip() == "feat: mr-1.1 work"
    )  # commit visible on the batch branch
    assert (
        _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == seat_tip_before
    )  # seat/container branch never advanced


def test_claim_group_refuses_when_worktree_is_wrong_branch(hive, fakebd, monkeypatch):
    """Defense-in-depth: if provisioning ever resolves the batch worktree onto a
    dir checked out on a different branch, claim_group hard-fails (non-zero) rather than stamping +
    claiming into the wrong tree — a collapsed seat can never silently commit on a wrong branch."""
    fakebd.seed("mr-1.1", title="a", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", labels=["batch:samefile"])

    real_ensure = worktree.ensure

    def _wrong_branch_ensure(cfg, hive, **kw):
        entry, target, _branch = real_ensure(cfg, hive, **kw)
        return entry, target, "wt/bead/epic/mr-1"  # pretend it resolved onto the seat branch

    monkeypatch.setattr(worktree, "ensure", _wrong_branch_ensure)
    with pytest.raises(typer.Exit):
        work.claim(bead="", as_="dev/group", group="mr-1.1,mr-1.2", hive="myrepo")
    assert not fakebd.did("update", "mr-1.1", "--claim")  # refused before any member claimed


def test_merge_group_empty_batch_gives_actionable_wrong_branch_hint(hive, fakebd, capsys):
    """merge --group on a batch branch with no delta must distinguish 'work landed on the wrong
    branch' from a genuinely empty group, pointing at the recovery path."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:samefile"])
    work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")  # claimed; nothing committed

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    err = capsys.readouterr().err
    assert "no commits" in err and "wrong branch" in err  # actionable, not the generic submit msg
    assert fakebd.beads["mr-1.1"]["status"] != "closed"  # nothing landed / closed


def test_merge_group_rejects_noncanonical_container_refresh_after_dispatch(hive, fakebd, capsys):
    """A dispatched batch rechecks its destination container immediately before landing."""
    epic = "mr-batch-late-refresh"
    members = [f"{epic}.1", f"{epic}.2"]
    fakebd.seed(epic, title="epic", issue_type="epic")
    fakebd.states[epic] = {"kickoff": "approved"}
    work.start(epic=epic, as_="disp/lead", hive="myrepo")
    _commit(_wt(hive, epic), "chore(mol): establish container", fname="container.txt")
    for member in members:
        fakebd.seed(member, title=member, parent=epic, labels=["batch:late-refresh"])
    work.claim(bead="", as_="dev/group", group=",".join(members), hive="myrepo")
    batch = _batch_wt(hive, "late-refresh")
    _commit(batch, "fix(batch): approved work", fname="batch.txt")
    work.submit(bead="", group=",".join(members), as_="dev/group", hive="myrepo")
    fakebd.resolve_review(members[0])
    _add_noncanonical_refresh_after_dispatch(hive, epic)

    capsys.readouterr()
    with pytest.raises(typer.Exit):
        work.merge(bead="", group=",".join(members), hive="myrepo")
    err = capsys.readouterr().err
    assert "unsafe container refresh" in err
    assert f"merge batch late-refresh into wt/bead/epic/{epic}" in err
    assert all(fakebd.beads[member]["status"] != "closed" for member in members)


def test_claim_collapse_preserves_existing_planner_batch_label(hive, fakebd):
    """The stamping is read-only w.r.t. existing planner labels: a child the planner already
    batched keeps its own label and is not re-stamped with batch:<epic>."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:planner"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:planner"])

    work.claim(bead="", as_="dev/group", collapse="mr-1", hive="myrepo")

    assert fakebd.beads["mr-1.1"]["labels"] == ["batch:planner"]  # untouched
    assert not fakebd.did("label", "add", "mr-1.1", "batch:mr-1")
    assert _batch_wt(hive, "planner").exists()  # claimed under the planner's group


def test_collapse_provisions_container_so_batch_lands_into_it_and_finish_succeeds(hive, fakebd):
    """bh-n5z3.2: collapse claim on a kicked-off epic provisions wt/bead/epic/<epic> ITSELF (no
    manual bh work start), so the batch forks off the container, merge --group lands INTO it (main
    untouched), and finish then lands the assembled container onto main."""
    fakebd.seed("mr-1", title="epic", issue_type="epic")
    fakebd.states["mr-1"] = {"kickoff": "approved"}
    fakebd.seed("mr-1.1", title="a", parent="mr-1")
    fakebd.seed("mr-1.2", title="b", parent="mr-1")
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()

    work.claim(bead="", as_="dev/group", collapse="mr-1", hive="myrepo")
    assert _mol_listed(hive, "mr-1") != ""  # collapse provisioned the container itself

    wt = _batch_wt(hive, "mr-1")
    _commit(wt, "feat: mr-1.1 work", fname="a.txt")
    _commit(wt, "feat: mr-1.2 work", fname="b.txt")
    work.submit(bead="", group="mr-1.1,mr-1.2", as_="dev/group", hive="myrepo")
    fakebd.resolve_review("mr-1.1")
    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    # the batch landed on the CONTAINER, not main
    assert _git("cat-file", "-e", "wt/bead/epic/mr-1:a.txt", cwd=hive.main).returncode == 0
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before  # main untouched

    # finish then lands the assembled container onto main
    work.finish(epic="mr-1", hive="myrepo")
    assert _git("cat-file", "-e", "main:a.txt", cwd=hive.main).returncode == 0
    assert fakebd.beads["mr-1"]["status"] == "closed"


def test_collapse_without_kickoff_does_not_provision_container(hive, fakebd):
    """Regression: an epic never kicked off keeps the fork-off-main behavior — collapse claims the
    batch but opens NO container branch (bh-n5z3.2)."""
    fakebd.seed("mr-2.1", title="a", parent="mr-2")  # no kickoff state on epic mr-2
    fakebd.seed("mr-2.2", title="b", parent="mr-2")
    work.claim(bead="", as_="dev/group", collapse="mr-2", hive="myrepo")
    assert _mol_listed(hive, "mr-2") == ""  # no container branch provisioned
    assert _batch_wt(hive, "mr-2").exists()  # batch still claimed (forked off main)


def test_claim_group_dotted_members_provision_container_when_kicked_off(hive, fakebd):
    """A dotted-member claim --group provisions the epic container too (bh-n5z3.2), matching
    per-bead claim's _maybe_open_molecule behavior."""
    fakebd.seed("mr-3", title="epic", issue_type="epic")
    fakebd.states["mr-3"] = {"kickoff": "approved"}
    fakebd.seed("mr-3.1", title="a", parent="mr-3", labels=["batch:g"])
    fakebd.seed("mr-3.2", title="b", parent="mr-3", labels=["batch:g"])
    work.claim(bead="", as_="dev/group", group="mr-3.1,mr-3.2", hive="myrepo")
    assert _mol_listed(hive, "mr-3") != ""  # container provisioned before the batch worktree


def test_claim_group_hash_id_members_provision_container_when_kicked_off(hive, fakebd):
    """Members whose ids carry no dotted epic prefix (`bh plan file` hash ids) resolve their epic
    from the parent link, so claim --group still opens the container (bh-bd8hq)."""
    fakebd.seed("mr-3", title="epic", issue_type="epic")
    fakebd.states["mr-3"] = {"kickoff": "approved"}
    fakebd.seed("mr-ab1", title="a", parent="mr-3", labels=["batch:g"])
    fakebd.seed("mr-cd2", title="b", parent="mr-3", labels=["batch:g"])
    work.claim(bead="", as_="dev/group", group="mr-ab1,mr-cd2", hive="myrepo")
    assert _mol_listed(hive, "mr-3") != ""


def test_claim_hash_id_child_opens_container_when_kicked_off(hive, fakebd):
    """Per-bead claim of a hash-id child opens its epic's container via the parent link."""
    fakebd.seed("mr-4", title="epic", issue_type="epic")
    fakebd.states["mr-4"] = {"kickoff": "approved"}
    fakebd.seed("mr-ef3", title="a", parent="mr-4")
    work.claim(bead="mr-ef3", as_="dev/child", hive="myrepo")
    assert _mol_listed(hive, "mr-4") != ""


def test_parent_epic_prefers_link_then_dotted_id_then_empty(fakebd, tmp_path):
    """The epic comes from the bd parent link; a dotted id is the fallback; a bare id with no
    parent has no epic (bh-bd8hq)."""
    fakebd.seed("mr-5", title="epic", issue_type="epic")
    fakebd.seed("mr-gh4", title="hash child", parent="mr-5")
    fakebd.seed("mr-6.1", title="dotted child")  # no parent field: dotted fallback
    fakebd.seed("mr-ij5", title="top level")
    assert work_logic.parent_epic("mr-gh4", tmp_path) == "mr-5"
    assert work_logic.parent_epic("mr-6.1", tmp_path) == "mr-6"
    assert work_logic.parent_epic("mr-ij5", tmp_path) == ""
    assert work_logic.parent_epic("mr-6.1", tmp_path, {"parent": "mr-9"}) == "mr-9"


def _claim_and_commit_batch(hive, fakebd, group="samefile", epic="mr-1"):
    """Kick off the container, claim a two-member batch, and lay down one conventional commit per
    bead in the shared batch worktree. Returns the batch worktree path."""
    _mol_branch(hive, epic)
    fakebd.seed(f"{epic}.1", title="a", parent=epic, labels=[f"batch:{group}"])
    fakebd.seed(f"{epic}.2", title="b", parent=epic, labels=[f"batch:{group}"])
    work.claim(bead="", as_="", group=f"{epic}.1,{epic}.2", hive="myrepo")
    wt = _batch_wt(hive, group)
    _commit(wt, f"feat: {epic}.1 work", fname="a.txt")
    _commit(wt, f"feat: {epic}.2 work", fname="b.txt")
    return wt


def _submit_and_approve_batch(hive, fakebd, group="samefile", epic="mr-1"):
    """Full pre-merge batch flow (bh-n5z3.4): claim + commit, then `submit --group` (opens ONE
    review gate naming every member) and `approve` any member (resolves it). Returns the batch
    worktree path — the merge --group green path now goes through review, closing the fail-open."""
    wt = _claim_and_commit_batch(hive, fakebd, group=group, epic=epic)
    work.submit(bead="", group=f"{epic}.1,{epic}.2", hive="myrepo")
    fakebd.resolve_review(f"{epic}.1")
    return wt


def test_submit_group_opens_one_gate_covering_every_member(hive, fakebd):
    """submit --group opens EXACTLY ONE review gate whose reason names every member, flips each to
    review=pending, and that one gate is visible to review_gates(m) for each member — so approve on
    ANY member resolves it (description-based gate identity)."""
    _claim_and_commit_batch(hive, fakebd)
    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    review = [g for g in fakebd.gates if work_logic.is_review_gate_desc(g["description"])]
    assert len(review) == 1  # exactly one gate for the whole batch
    assert "mr-1.1" in review[0]["description"] and "mr-1.2" in review[0]["description"]
    assert fakebd.states["mr-1.1"]["review"] == "pending"
    assert fakebd.states["mr-1.2"]["review"] == "pending"
    # every member sees the one open gate; approving via the OTHER member resolves it
    assert work_logic.review_gates("mr-1.1", hive.main)[0]  # open gate visible to mr-1.1
    fakebd.resolve_review("mr-1.2")
    assert all(g["status"] == "closed" for g in review)


def test_submit_group_refuses_missing_batch_worktree(hive, fakebd):
    """submit --group on a group that was never claimed (no wt/batch/<group> branch) refuses."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:samefile"])
    with pytest.raises(typer.Exit):
        work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")


def test_merge_group_fails_closed_without_a_resolved_review_gate(hive, fakebd, capsys):
    """Under review_gate:human a batch that was never submitted/approved has no resolved review
    gate — merge --group refuses (fail-closed) with the submit --group / approve recipe, landing
    nothing (bh-n5z3.4)."""
    _claim_and_commit_batch(hive, fakebd)  # committed but NOT submitted/approved
    before = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    err = capsys.readouterr().err
    assert "no resolved review gate" in err
    assert "submit --group" in err and "approve" in err
    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == before
    assert fakebd.beads["mr-1.1"]["status"] != "closed"


def test_merge_group_lands_one_bubble_with_per_bead_commits_and_closes_all(hive, fakebd):
    """merge --group validates once, lands ONE --no-ff bubble into the molecule (per-bead commits
    preserved inside → bisectable), closes every member, and leaves the integration branch alone."""
    _submit_and_approve_batch(hive, fakebd)
    main_before = _git("rev-parse", "main", cwd=hive.main).stdout.strip()
    calls_before_merge = len(fakebd.calls)

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    merge_calls = [args for _actor, args in fakebd.calls[calls_before_merge:]]
    assert sum(args[:1] == ["list"] and "--id" in args for args in merge_calls) == 1
    assert not any(args[:1] == ["state"] for args in merge_calls)

    # ONE --no-ff bubble on the molecule branch, subject "chore(merge): batch <group>"
    assert _git("log", "-1", "--format=%s", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == (
        "chore(merge): batch samefile"
    )
    parents = _git(
        "rev-list", "--parents", "-n", "1", "wt/bead/epic/mr-1", cwd=hive.main
    ).stdout.split()
    assert len(parents) == 3  # merge commit + two parents
    # per-bead commits live INSIDE the one bubble (lossless / bisectable)
    subjects = _git("log", "--format=%s", "wt/bead/epic/mr-1", cwd=hive.main).stdout.split("\n")
    assert "feat: mr-1.1 work" in subjects and "feat: mr-1.2 work" in subjects
    # both members' changes landed
    assert _git("cat-file", "-e", "wt/bead/epic/mr-1:a.txt", cwd=hive.main).returncode == 0
    assert _git("cat-file", "-e", "wt/bead/epic/mr-1:b.txt", cwd=hive.main).returncode == 0
    # every member closed (with the batch reason), integration branch untouched, slot released
    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.beads["mr-1.2"]["status"] == "closed"
    assert fakebd.did("close", "mr-1.1", "--reason", "merged in batch samefile")
    assert fakebd.did("close", "mr-1.2", "--reason", "merged in batch samefile")
    assert _git("rev-parse", "main", cwd=hive.main).stdout.strip() == main_before
    assert fakebd.did("merge-slot", "acquire") and fakebd.did("merge-slot", "release")


def test_merge_group_workspace_precondition_preserves_both_verdicts(hive, fakebd, capsys):
    _submit_and_approve_batch(hive, fakebd)
    members = ("mr-1.1", "mr-1.2")
    for member in members:
        fakebd.states[member]["review"] = "approved"
    base = "wt/bead/epic/mr-1"
    before = _git("rev-parse", base, cwd=hive.main).stdout.strip()
    # This collides with a file the batch will add, so Git must refuse regardless of how
    # unrelated untracked scratch is classified by the merge cleanliness policy.
    operator_file = hive.main / "a.txt"
    operator_file.write_text("operator work")
    workspace_status = _git("status", "--porcelain", "--untracked-files=all", cwd=hive.main).stdout
    operator_bytes = operator_file.read_bytes()
    calls_before = len(fakebd.calls)

    with pytest.raises(typer.Exit):
        work.merge(bead="", group=",".join(members), hive="myrepo")

    err = capsys.readouterr().err
    assert "aborted, nothing landed" in err and "conflict" not in err
    assert all(fakebd.states[m]["review"] == "approved" for m in members)
    assert not any(
        args[0] in ("note", "set-state") and len(args) > 1 and args[1] in members
        for _actor, args in fakebd.calls[calls_before:]
    )
    assert _git("rev-parse", base, cwd=hive.main).stdout.strip() == before
    assert (
        _git("status", "--porcelain", "--untracked-files=all", cwd=hive.main).stdout
        == workspace_status
    )
    assert operator_file.read_bytes() == operator_bytes
    operator_file.unlink()
    work.merge(bead="", group=",".join(members), hive="myrepo")
    assert all(fakebd.beads[m]["status"] == "closed" for m in members)


def test_merge_group_closes_members_as_assignee_without_needing_force(hive, fakebd):
    """bh-r8el for the batch path: each member is closed AS ITS OWN ASSIGNEE, so `bd close`'s
    real assignee-vs-actor guard (simulated here) never trips and --force is never needed."""
    _submit_and_approve_batch(hive, fakebd)
    fakebd.close_actor_guard.update({"mr-1.1", "mr-1.2"})

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    for m in ("mr-1.1", "mr-1.2"):
        assert fakebd.beads[m]["status"] == "closed"
        close_calls = [(actor, args) for actor, args in fakebd.calls if args[:2] == ["close", m]]
        assert len(close_calls) == 1  # closed on the first (actor=assignee) attempt
        actor, args = close_calls[0]
        assert actor == fakebd.beads[m]["assignee"]
        assert "--force" not in args


def test_merge_group_reports_failure_and_exits_nonzero_when_a_member_cannot_close(
    hive, fakebd, capsys
):
    """bh-3nuo for the batch path: when a member genuinely cannot be closed, the summary must not
    claim "and closed all members" and the verb must exit non-zero — the bubble already landed;
    only that member's bookkeeping close failed."""
    _submit_and_approve_batch(hive, fakebd)
    fakebd.close_always_fails.add("mr-1.2")

    with pytest.raises(typer.Exit) as ei:
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert ei.value.exit_code != 0
    combined = "".join(capsys.readouterr())
    assert "and closed all members" not in combined
    assert "FAILED to close" in combined and "mr-1.2" in combined
    assert fakebd.beads["mr-1.1"]["status"] == "closed"  # the other member still closed fine
    assert fakebd.beads["mr-1.2"]["status"] != "closed"
    # the bubble itself still landed on the molecule — only the close bookkeeping failed
    assert (
        _git("log", "-1", "--format=%s", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()
        == "chore(merge): batch samefile"
    )


def test_merge_group_relaxed_budget_admits_cohesive_batch(hive, fakebd, monkeypatch):
    """The history budget for a batch is per-bead-commits × members, not the flat single-bead cap:
    with max_commits pinned to 1, a 2-commit batch (which the flat cap would reject) still lands."""
    # the flat single-bead cap (1) rejects the same 2-commit history the relaxed cap (1×2) admits
    assert not work._history_ok(2, ["feat: one", "feat: two"], 1)[0]
    assert work._history_ok(2, ["feat: one", "feat: two"], 2)[0]

    monkeypatch.setattr(config, "max_commits", lambda cfg, entry: 1)
    _submit_and_approve_batch(hive, fakebd)  # two per-bead commits on the batch branch

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")  # raises if the cap weren't relaxed

    assert fakebd.beads["mr-1.1"]["status"] == "closed"
    assert fakebd.beads["mr-1.2"]["status"] == "closed"


def test_merge_group_refuses_open_gate_and_drops_nothing(hive, fakebd):
    """If any member's review gate is still open the batch isn't approved — refuse, leaving the
    molecule untouched and no member closed."""
    _claim_and_commit_batch(hive, fakebd)
    fakebd.gates.append({"id": "g0", "status": "open", "description": "blocks mr-1.2"})
    before = _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip()

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert _git("rev-parse", "wt/bead/epic/mr-1", cwd=hive.main).stdout.strip() == before
    assert fakebd.beads["mr-1.1"]["status"] != "closed"
    assert fakebd.beads["mr-1.2"]["status"] != "closed"


def test_merge_group_rm_removes_shared_worktree(hive, fakebd):
    _submit_and_approve_batch(hive, fakebd)
    assert _batch_wt(hive, "samefile").exists()
    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo", rm=True)
    assert not _batch_wt(hive, "samefile").exists()


def test_submit_batch_member_gets_batch_procedure_error(hive, fakebd, capsys):
    """A batch member has no per-bead worktree — per-bead submit points at the group procedure
    (wt/batch/<grp>, submit --group, merge --group), not the misleading 'claim it first'
    (bh-n5z3.7)."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    with pytest.raises(typer.Exit):
        work.submit(bead="mr-1.1", hive="myrepo")
    err = capsys.readouterr().err
    assert "batch:samefile" in err
    assert "wt/batch/samefile" in err
    assert "submit --group" in err and "merge --group" in err
    assert "claim it first" not in err


def test_check_batch_member_runs_in_shared_worktree(hive, fakebd):
    """check on a batch member (no per-bead worktree) redirects to the shared wt/batch worktree
    and validates there rather than erroring — check is read-only, so the redirect is safe."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:samefile"])
    work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")  # provisions the batch wt
    # "true" validate_cmd → exit 0, no raise; the point is it ran in the batch worktree, not errored
    work.check(bead="mr-1.1", hive="myrepo")


def test_check_batch_member_without_worktree_names_procedure(hive, fakebd, capsys):
    """A batch member whose group was never claimed (no wt/batch worktree) still gets the batch
    procedure error from check, not 'claim it first' (bh-n5z3.7)."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    with pytest.raises(typer.Exit):
        work.check(bead="mr-1.1", hive="myrepo")
    err = capsys.readouterr().err
    assert "submit --group" in err and "batch:samefile" in err
    assert "claim it first" not in err


# ---- bh-c3nf: a batch member must never resolve to a per-bead worktree -----


def _claimed_batch_member_bounced(hive, fakebd, group="samefile", epic="mr-1"):
    """A claimed two-member batch with real work committed on the shared branch, one member then
    bounced to review=changes-requested — the exact state `resume` is entered from."""
    _mol_branch(hive, epic)
    fakebd.seed(f"{epic}.1", title="a", parent=epic, labels=[f"batch:{group}"])
    fakebd.seed(f"{epic}.2", title="b", parent=epic, labels=[f"batch:{group}"])
    work.claim(bead="", as_="", group=f"{epic}.1,{epic}.2", hive="myrepo")
    _commit(_batch_wt(hive, group), "feat(a): the group's actual work")
    fakebd.states.setdefault(f"{epic}.1", {})["review"] = "changes-requested"


def test_resume_batch_member_reattaches_shared_worktree_not_a_stray(hive, fakebd, capsys):
    """resume on a BATCH member re-attaches the shared wt/batch/<grp> worktree and provisions NO
    per-bead one (bh-c3nf). The stray it used to create forked off the container tip and held none
    of the group's work — observed live as wt/bead/issue/bh-hsus.3 while every commit sat on
    wt/batch/bh-hsus."""
    _claimed_batch_member_bounced(hive, fakebd)

    work.resume(bead="mr-1.1", as_="", hive="myrepo")

    assert not _wt_of(hive, "mr-1.1").exists()  # no stray worktree dir
    branches = _git("branch", "--list", "wt/bead/issue/mr-1.1", cwd=hive.main).stdout
    assert not branches.strip()  # and no stray branch behind it
    assert str(_batch_wt(hive, "samefile")) in capsys.readouterr().out


def test_check_batch_member_ignores_a_stray_per_bead_worktree(hive, fakebd, monkeypatch):
    """THE false green (bh-c3nf). A batch member carrying a stray per-bead worktree must STILL
    validate the shared batch tree. The old guard hung off `not target.exists()`, so any stray dir
    shadowed the redirect — and because a green `check` seeds the verdict ledger `submit` reuses,
    validating the stray wrote a green for a sha that never contained the change."""
    _claimed_batch_member_bounced(hive, fakebd)
    # the stray, provisioned exactly as the pre-fix `resume` did it
    worktree.ensure(config.load(), "myrepo", "mr-1.1")
    assert _wt_of(hive, "mr-1.1").exists()

    ran_in: list[str] = []
    monkeypatch.setattr(
        work, "run", lambda *a, **kw: ran_in.append(str(kw.get("cwd"))) or _CP(0, "", "")
    )
    work.check(bead="mr-1.1", hive="myrepo")

    assert ran_in == [str(_batch_wt(hive, "samefile"))]
    assert str(_wt_of(hive, "mr-1.1")) not in ran_in


def test_check_batch_member_ledger_records_the_batch_sha_not_the_strays(hive, fakebd):
    """The acceptance stated as the ledger sees it: no false-green verdict can reach the ledger
    `submit` reuses. The stray sits at the container tip; the batch branch carries the work — so
    the two shas differ, and the recorded one must be the batch's (bh-c3nf)."""
    _claimed_batch_member_bounced(hive, fakebd)
    worktree.ensure(config.load(), "myrepo", "mr-1.1")
    stray_sha = _git("rev-parse", "HEAD", cwd=_wt_of(hive, "mr-1.1")).stdout.strip()
    batch_sha = _git("rev-parse", "HEAD", cwd=_batch_wt(hive, "samefile")).stdout.strip()
    assert stray_sha != batch_sha  # the stray really does hold none of the work

    work.check(bead="mr-1.1", hive="myrepo")

    cfg = config.load()
    entry = worktree.locate(cfg, "myrepo", "mr-1.1")[0]
    cmd = config.validate_cmd(cfg, entry)
    assert validation_ledger.green_verdict(entry, batch_sha, cmd) is not None
    assert validation_ledger.green_verdict(entry, stray_sha, cmd) is None


def test_merge_group_refuses_a_stray_positional_instead_of_dropping_it(hive, fakebd, capsys):
    """`--group a b` (space- not comma-separated) binds only `a` to --group and drops `b` into the
    positional. `submit` already refuses that; `merge` ignored it — so the batch BRANCH merged
    whole while only `a` was closed, reported as '1 beads' (bh-c3nf, observed on bh-hsus). Refuse
    and name the correct form rather than silently undercounting."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:samefile"])

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.2", group="mr-1.1", hive="myrepo", rm=False, molecule=False)

    err = capsys.readouterr().err
    assert "not both" in err
    assert "--group mr-1.1,mr-1.2" in err  # the correct form, spelled out
    assert fakebd.beads["mr-1.1"]["status"] != "closed"  # nothing merged, nothing closed
    assert fakebd.beads["mr-1.2"]["status"] != "closed"


# ---- review (merger/reviewer walkthrough packet) ---------------------------


def test_review_molecule_aggregates_intent_and_change(hive, fakebd, capsys):
    """Molecule review: epic brief + every child's acceptance + the container change vs main."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["title"] = "the epic"
    fakebd.beads["mr-1.1"]["acceptance_criteria"] = "accept one"
    fakebd.beads["mr-1.2"]["acceptance_criteria"] = "accept two"

    work.review(bead="mr-1", run_validate=False, demo=False, view=["stat"], hive="myrepo")
    out = capsys.readouterr().out

    assert "# mr-1  the epic" in out
    assert "## Molecule children (2)" in out
    assert "accept one" in out and "accept two" in out
    assert "## Change (wt/bead/epic/mr-1 vs main)" in out
    assert "change.txt" in out  # the child merges show up in the stat view


def test_review_molecule_intent_excludes_a_detached_dotted_prefix_match(
    monkeypatch, tmp_path, capsys
):
    rows = [
        {
            "id": "mr-1.1",
            "parent": "mr-1",
            "status": "open",
            "issue_type": "task",
            "title": "attached",
            "acceptance_criteria": "keep me",
        },
        {
            "id": "mr-1.2",
            "parent": "mr-other",
            "status": "open",
            "issue_type": "task",
            "title": "detached",
            "acceptance_criteria": "do not review me",
        },
    ]
    monkeypatch.setattr(
        bd_mod,
        "_run",
        lambda *_args, **_kwargs: _CP(0, json.dumps(rows), ""),
    )
    monkeypatch.setattr(bd_mod, "show", lambda *_args: {"id": "mr-1", "title": "epic"})
    monkeypatch.setattr(work, "_print_brief", lambda *_args: None)

    work_show._review_molecule_intent({}, {}, "mr-1", tmp_path)

    out = capsys.readouterr().out
    assert "## Molecule children (1)" in out
    assert "keep me" in out
    assert "do not review me" not in out


def test_review_bead_mode_shows_brief_and_change(hive, fakebd, capsys):
    """A bead with no wt/bead/epic/<id> branch reviews wt/bead/<id> against the integration base."""
    fakebd.seed("mr-5", title="lone bead", description="do the thing")
    work.claim(bead="mr-5", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-5"), "feat: mr-5 work")

    work.review(bead="mr-5", run_validate=False, demo=False, view=["log"], hive="myrepo")
    out = capsys.readouterr().out

    assert "# mr-5  lone bead" in out
    assert "do the thing" in out
    assert "feat: mr-5 work" in out


def test_review_run_reports_validate_exit(hive, fakebd, capsys):
    fakebd.seed("mr-5", title="t")
    work.claim(bead="mr-5", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-5"), "feat: mr-5")

    work.review(bead="mr-5", run_validate=True, demo=False, view=["log"], hive="myrepo")
    out = capsys.readouterr().out
    assert "## Validation (true)" in out  # CONFIG_YAML validate_cmd
    assert "validate exit 0" in out


def test_review_run_defaults_fresh_never_reuses_verdict(hive, fakebd, monkeypatch, capsys):
    """review --run defaults to a FRESH clean-checkout validation (reviewer expectation): a green
    verdict recorded at submit is ignored unless --no-fresh explicitly opts in (bh-dfx0)."""
    log = _logging_validate(hive, monkeypatch)
    fakebd.seed("mr-174", title="t")
    work.claim(bead="mr-174", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-174"), "feat: mr-174")
    work.submit(bead="mr-174", hive="myrepo")  # records the green verdict
    assert _run_count(log) == 1

    work.review(
        bead="mr-174", run_validate=True, demo=False, fresh=True, view=["log"], hive="myrepo"
    )
    assert _run_count(log) == 2  # default fresh: ran again despite the recorded green
    assert "validation verdict reused" not in capsys.readouterr().out


def test_review_run_no_fresh_reuses_green_verdict(hive, fakebd, monkeypatch, capsys):
    """--no-fresh is the explicit escape hatch: review --run reuses the recorded green verdict
    for the exact (sha, cmd) and skips the checkout, saying so."""
    log = _logging_validate(hive, monkeypatch)
    fakebd.seed("mr-175", title="t")
    work.claim(bead="mr-175", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-175"), "feat: mr-175")
    work.submit(bead="mr-175", hive="myrepo")
    assert _run_count(log) == 1

    work.review(
        bead="mr-175", run_validate=True, demo=False, fresh=False, view=["log"], hive="myrepo"
    )
    assert _run_count(log) == 1  # reused — no second run
    out = capsys.readouterr().out
    assert "validation verdict reused" in out
    assert "validate exit 0" in out


def test_review_demo_none_then_runs_when_configured(hive, fakebd, capsys):
    fakebd.seed("mr-5", title="t")
    work.claim(bead="mr-5", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-5"), "feat: mr-5")

    # CONFIG_YAML has no demo_cmd → review --demo says so
    work.review(bead="mr-5", run_validate=False, demo=True, view=["log"], hive="myrepo")
    assert "no demo_cmd configured" in capsys.readouterr().out

    # configure demo_cmd → review --demo runs it from a clean checkout
    hive.cfg_path.write_text(
        CONFIG_YAML.replace('validate_cmd: "true"', 'validate_cmd: "true"\n  demo_cmd: "true"')
    )
    work.review(bead="mr-5", run_validate=False, demo=True, view=["log"], hive="myrepo")
    out = capsys.readouterr().out
    assert "## Demo (true)" in out and "demo exit 0" in out


# ---- bh-87ktb: review must resolve + refuse the same way batch verbs already do -----------


def test_review_batch_member_validates_shared_batch_branch_not_stale_per_bead(hive, fakebd, capsys):
    """THE false green (bh-87ktb, recorded on bh-r59o1.6, group acleanup, base 7a0091b). A batch
    member's `wt/bead/issue/<id>` branch is provisioned once and never advances; review --run used
    to resolve THAT branch, print "no commits over {base}", and validate it anyway — green for a
    tree that never contained the change. review must resolve + validate the shared
    wt/batch/<group> branch instead, and a stray per-bead branch/worktree (present exactly as it
    was on the real incident) must not shadow that redirect."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:acleanup"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:acleanup"])
    work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")
    _commit(_batch_wt(hive, "acleanup"), "feat(a): the real change under review")
    # the stray per-bead branch at base — provisioned exactly as a plain `claim` would leave it
    worktree.ensure(config.load(), "myrepo", "mr-1.1")
    assert _wt_of(hive, "mr-1.1").exists()

    work.review(bead="mr-1.1", run_validate=True, demo=False, view=["log"], hive="myrepo")

    out = capsys.readouterr().out
    assert "## Change (wt/batch/acleanup vs main)" in out
    assert "the real change under review" in out
    assert "no commits over" not in out
    assert "## Validation" in out and "validate exit 0" in out


def test_review_batch_member_with_empty_batch_branch_still_refuses(hive, fakebd, capsys):
    """Even with resolution fixed, a batch member whose shared batch branch genuinely has 0
    commits over base must REFUSE --run (nonzero exit, validate_cmd never invoked) rather than
    validate a no-op tree (bh-87ktb bar (b))."""
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:acleanup"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:acleanup"])
    work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")  # no commits made

    with pytest.raises(typer.Exit):
        work.review(bead="mr-1.1", run_validate=True, demo=False, view=["log"], hive="myrepo")

    out = capsys.readouterr().out
    assert "no commits over" in out
    assert "## Validation" not in out  # validate_cmd never invoked


def test_review_run_refuses_empty_non_batch_bead_branch(hive, fakebd, capsys):
    """Non-batch leaf bead with no commits over base: review --run REFUSES (bh-87ktb bar (a))
    instead of the old print-a-warning-then-validate-anyway false green. The molecule container
    and plain-leaf-bead happy paths (test_review_molecule_aggregates_intent_and_change /
    test_review_bead_mode_shows_brief_and_change) are unaffected — this is the empty-branch case
    those don't cover."""
    fakebd.seed("mr-9", title="t")
    work.claim(bead="mr-9", as_="", hive="myrepo")  # no commit — branch sits at base

    with pytest.raises(typer.Exit):
        work.review(bead="mr-9", run_validate=True, demo=False, view=["log"], hive="myrepo")

    out = capsys.readouterr().out
    assert "no commits over" in out
    assert "## Validation" not in out


# ---- ws work schedule: work.dispatch.mode wiring (fanout | collapsed | auto) ----------------


def _dispatch_cfg(mode, *, auto_budget=None):
    """CONFIG_YAML with a `work.dispatch` block (mode + optional auto_budget)."""
    lines = ["  dispatch:", f"    mode: {mode}"]
    if auto_budget is not None:
        lines.append(f"    auto_budget: {auto_budget}")
    block = "\n".join(lines)
    return CONFIG_YAML.replace('review_gate: "human"', f'review_gate: "human"\n{block}')


def _seed_child(fakebd, bead_id, *, labels=None):
    fakebd.seed(bead_id, title=bead_id, parent="mr-epic", labels=list(labels or []))


def test_schedule_fanout_mode_is_the_default_and_fans_out(hive, fakebd, capsys):
    # No dispatch block → mode fanout: independent beads stay singletons, no groups.
    _seed_child(fakebd, "mr-1")
    _seed_child(fakebd, "mr-2")
    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["groups"] == []
    assert sorted(row["id"] for row in payload["singletons"]) == ["mr-1", "mr-2"]


def test_schedule_singletons_and_coordinators_carry_headless_mode(hive, fakebd, capsys):
    """bh-6t49w.7: every launch unit's cost-model decision carries a `mode` field, computed
    from `localloop.headless_capable` on the SAME `role` already threaded through
    `resolve_launch_decision` — developer singletons and dispatcher coordinators are both in
    `ROLE_FOR_ACTION`'s roster, so both come back `headless-safe`."""
    _seed_child(fakebd, "mr-1")
    fakebd.seed("mr-ws.1", title="child epic", parent="mr-epic", issue_type="epic")
    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["singletons"][0]["mode"] == "headless-safe"
    assert payload["coordinators"][0]["mode"] == "headless-safe"


def test_schedule_skips_batch_whose_group_branch_already_merged(hive, fakebd, capsys):
    # bh-bfoy: a stale batch: label whose wt/batch/<group> branch already merged must NOT be
    # resurrected as a batch — schedule leaves its members as ordinary singletons.
    _seed_child(fakebd, "mr-1", labels=["batch:dead"])
    _seed_child(fakebd, "mr-2", labels=["batch:dead"])
    _git("branch", "wt/batch/dead", "main", cwd=hive.main)  # branch is an ancestor of main → merged

    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["groups"] == []
    assert sorted(row["id"] for row in payload["singletons"]) == ["mr-1", "mr-2"]


def test_schedule_honors_batch_when_group_branch_not_merged(hive, fakebd, capsys):
    # Contrast: a live batch (branch exists but ahead of main, not merged) is still grouped —
    # the guard only skips genuinely-merged group branches.
    _seed_child(fakebd, "mr-1", labels=["batch:live"])
    _seed_child(fakebd, "mr-2", labels=["batch:live"])
    _git("branch", "wt/batch/live", "main", cwd=hive.main)
    _git("checkout", "-q", "wt/batch/live", cwd=hive.main)
    (hive.main / "batchwork.txt").write_text("x")
    _git("add", "-A", cwd=hive.main)
    _git("commit", "-qm", "feat: batch work", cwd=hive.main)  # ahead of main → not merged
    _git("checkout", "-q", "main", cwd=hive.main)

    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)

    payload = json.loads(capsys.readouterr().out)
    assert len(payload["groups"]) == 1
    assert payload["groups"][0]["kind"] == "planner"
    assert sorted(payload["groups"][0]["ids"]) == ["mr-1", "mr-2"]


def test_schedule_collapsed_mode_forces_one_group_with_complete_blocked_decision(
    hive, fakebd, capsys
):
    # mode=collapsed collapses beads that would otherwise fan out into ONE collapsed group,
    # and reports the full model decision. This legacy config has no canonical routes, so the
    # launch is explicitly blocked rather than inventing a concrete model.
    hive.cfg_path.write_text(_dispatch_cfg("collapsed"))
    _seed_child(fakebd, "mr-1", labels=["model:sonnet"])
    _seed_child(fakebd, "mr-2", labels=["model:opus"])
    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["groups"]) == 1
    g = payload["groups"][0]
    assert g["kind"] == "collapsed"
    assert sorted(g["ids"]) == ["mr-1", "mr-2"]
    assert g["complexity"] == "MEDIUM"
    assert g["selected_model"] is None
    assert g["model"] is None  # deprecated alias follows selected_model
    assert "launch_model" not in g
    assert "model_deprecation" not in g
    assert g["blocked"] is True
    assert "launch_model" not in json.dumps(payload)
    assert payload["singletons"] == []


def test_schedule_collapsed_group_prints_claim_hint(hive, fakebd, capsys):
    """bh-n5z3.5: schedule (text mode) prints an actionable `claim --group <ids>` line per
    collapsed group, so the operator runs the exact claim the scheduler implies (which self-heals
    the missing batch label)."""
    hive.cfg_path.write_text(_dispatch_cfg("collapsed"))
    _seed_child(fakebd, "mr-1", labels=["model:sonnet"])
    _seed_child(fakebd, "mr-2", labels=["model:opus"])
    work.schedule(epic="mr-epic", hive="myrepo", as_json=False)  # text mode
    out = capsys.readouterr().out
    assert "work claim --group mr-1,mr-2" in out


def test_schedule_auto_mode_collapses_small_epic_under_budget(hive, fakebd, capsys):
    # mode=auto with a cheap epic (xs+s = 3 ≤ budget) → collapse into one group.
    hive.cfg_path.write_text(_dispatch_cfg("auto", auto_budget=8))
    _seed_child(fakebd, "mr-1", labels=["size:xs"])
    _seed_child(fakebd, "mr-2", labels=["size:s"])
    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["groups"]) == 1
    assert payload["groups"][0]["kind"] == "collapsed"
    assert payload["singletons"] == []


def test_schedule_auto_mode_fans_out_when_over_budget(hive, fakebd, capsys):
    # mode=auto with cost over budget (l+xl = 9 > 8) → falls back to fanout (singletons).
    hive.cfg_path.write_text(_dispatch_cfg("auto", auto_budget=8))
    _seed_child(fakebd, "mr-1", labels=["size:l"])
    _seed_child(fakebd, "mr-2", labels=["size:xl"])
    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["groups"] == []
    assert sorted(row["id"] for row in payload["singletons"]) == ["mr-1", "mr-2"]


def test_schedule_dispatches_child_epic_to_a_nested_coordinator(hive, fakebd, capsys):
    # Dispatch-by-type (xn3o.8): a child EPIC is surfaced as a nested-coordinator dispatch, never a
    # developer singleton/group; a sibling leaf issue still fans out. max_depth (default 2 ≥ 1) →
    # the child epic runs as a nested-coordinator Task.
    fakebd.seed(
        "mr-ws.1", title="child epic", parent="mr-epic", issue_type="epic", labels=["model:opus"]
    )
    _seed_child(fakebd, "mr-2", labels=["model:sonnet"])
    work.schedule(epic="mr-epic", hive="myrepo", as_json=True)
    payload = json.loads(capsys.readouterr().out)
    coordinator = payload["coordinators"][0]
    assert coordinator["id"] == "mr-ws.1"
    assert coordinator["dispatch"] == "nested-coordinator Task"
    assert coordinator["selected_model"] is None
    assert [row["id"] for row in payload["singletons"]] == ["mr-2"]  # leaf still fans out
    assert all("mr-ws.1" not in g["ids"] for g in payload["groups"])
    assert payload["max_depth"] == 2


# --- bh-fr0a: merge-bubble subjects must be Conventional-Commits-compliant (no version bump) ---

# The exact commitizen `cz check` pattern this hive enforces via lefthook's commit-msg job
# (lefthook.yml → cz check). A merge subject that fails this regex makes every merge
# verb (merge / merge --group / finish) abort on a hook-enforcing hive — the bh-fr0a bug.
_CZ_CONVENTIONAL = re.compile(
    r"(?s)(build|bump|chore|ci|docs|feat|fix|perf|refactor|revert|style|test)"
    r"(\(\S+\))?!?: ([^\n\r]+)((\n\n.*)|(\s*))?$"
)


# The four merge-bubble subjects bh generates, mirroring each construction site's f-string:
#   work.py            → "chore(merge): molecule <epic>"  (finish / merge --molecule)
#   work.py            → "chore(merge): bead <bead>"      (merge <bead>)
#   work_group.py      → "chore(merge): batch <group>"    (merge --group)
#   worktree_merge.py  → "chore(merge): <branch>"         (fallback message)
_MERGE_SUBJECTS = [
    "chore(merge): molecule mr-1",
    "chore(merge): bead mr-1.2",
    "chore(merge): batch samefile",
    "chore(merge): wt/bead/issue/mr-3",
]


@pytest.mark.parametrize("subject", _MERGE_SUBJECTS)
def test_merge_subjects_are_conventional(subject):
    # Every generated merge-bubble subject satisfies commitizen's conventional pattern, so
    # `cz check` in the commit-msg hook accepts it and the merge lands.
    assert _CZ_CONVENTIONAL.match(subject), f"non-conventional merge subject: {subject!r}"


@pytest.mark.parametrize("subject", _MERGE_SUBJECTS)
def test_merge_subjects_never_trigger_a_version_bump(subject):
    # A merge bubble must never contribute a release bump — the per-bead commits inside carry
    # that. So the type is never feat/fix and there is no `!` breaking-change marker.
    type_token = subject.split("(", 1)[0].split(":", 1)[0]
    assert type_token not in ("feat", "fix"), f"bump-triggering type in merge subject: {subject!r}"
    assert "!:" not in subject, f"breaking-change marker in merge subject: {subject!r}"
    assert not subject.startswith(("feat", "fix")), f"bump-triggering subject: {subject!r}"


# ---- bh-1b0rc.2: git.commits linkage — submit/merge append the landed sha(s) onto the bead ----
#
# docs/design/bead-commit-linkage-contract.md is the binding contract; `git_linkage.py` carries
# the accumulate/idempotent-write algorithm (unit-tested standalone in test_git_linkage.py). These
# are the integration-style round trips: does driving a real bead through `submit`/`merge` (single,
# group, molecule) actually leave the right full SHAs in `metadata["git.commits"]`.


def _head_sha(path) -> str:
    return _git("rev-parse", "HEAD", cwd=path).stdout.strip()


def _linkage(fakebd, bead) -> list[str]:
    return json.loads(fakebd.beads[bead]["metadata"]["git.commits"])


def test_submit_records_every_branch_commit_oldest_first(hive, fakebd):
    fakebd.seed("mr-400", title="t")
    work.claim(bead="mr-400", as_="", hive="myrepo")
    wt = _wt(hive, "mr-400")
    _commit(wt, "feat: first")
    sha1 = _head_sha(wt)
    _commit(wt, "fix: second")
    sha2 = _head_sha(wt)

    work.submit(bead="mr-400", hive="myrepo")

    recorded = _linkage(fakebd, "mr-400")
    assert recorded == [sha1, sha2]  # oldest-first, matching the contract's append order
    assert all(len(s) == 40 for s in recorded)  # full SHAs, never abbreviated


def test_resubmit_same_sha_writes_no_duplicate_linkage(hive, fakebd):
    """Idempotent: re-submitting the same branch tip must not append a duplicate entry, and per
    the contract's step 3 must skip the `bd update --set-metadata` call outright."""
    fakebd.seed("mr-401", title="t")
    work.claim(bead="mr-401", as_="", hive="myrepo")
    wt = _wt(hive, "mr-401")
    _commit(wt, "feat: only")
    sha = _head_sha(wt)

    work.submit(bead="mr-401", hive="myrepo")
    calls_before = len(fakebd.calls)
    work.submit(bead="mr-401", hive="myrepo")  # resubmit, same sha — the reuse-open-gate path

    assert _linkage(fakebd, "mr-401") == [sha]
    assert not any(
        args[0] == "update" and "--set-metadata" in args
        for _actor, args in fakebd.calls[calls_before:]
    )


def test_submit_and_merge_roundtrip_records_branch_then_merge_commit(hive, fakebd):
    """The full bh-1b0rc.2 acceptance round trip: submit records the bead's own branch commit(s);
    merge appends the `--no-ff` merge commit's own sha onto the SAME bead — zero message parsing
    needed to recover either afterward."""
    fakebd.seed("mr-402", title="t")
    work.claim(bead="mr-402", as_="", hive="myrepo")
    wt = _wt(hive, "mr-402")
    _commit(wt, "feat: the change")
    branch_sha = _head_sha(wt)

    work.submit(bead="mr-402", hive="myrepo")
    assert _linkage(fakebd, "mr-402") == [branch_sha]

    fakebd.resolve_review("mr-402")
    work.merge(bead="mr-402", hive="myrepo", rm=False, molecule=False)

    recorded = _linkage(fakebd, "mr-402")
    assert recorded[0] == branch_sha
    assert len(recorded) == 2  # + the merge commit
    merge_sha = recorded[1]
    assert merge_sha != branch_sha
    parents = _git("rev-list", "--parents", "-n", "1", merge_sha, cwd=hive.main).stdout.split()
    assert branch_sha in parents  # the recorded merge sha really merges the bead's own commit


def test_remerge_after_already_recorded_is_idempotent(hive, fakebd):
    """Re-running `record_commits` directly against a sha already recorded (simulating a second
    writer pass, e.g. a re-run of merge bookkeeping) changes nothing — no duplicate, no new call."""
    fakebd.seed("mr-403", title="t")
    work.claim(bead="mr-403", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-403"), "feat: x")
    work.submit(bead="mr-403", hive="myrepo")
    fakebd.approve("mr-403")
    work.merge(bead="mr-403", hive="myrepo", rm=False, molecule=False)
    before = _linkage(fakebd, "mr-403")

    wrote_again = git_linkage.record_commits("mr-403", hive.main, before)

    assert wrote_again is False
    assert _linkage(fakebd, "mr-403") == before


def test_merge_bead_rollback_never_records_the_rolled_back_merge_sha(hive, fakebd):
    """bh-1b0rc.2: `_postland_revalidate_bead`'s rollback path raises BEFORE `_record_merge_commit`
    runs, so a merge sha that got rolled back never lands in `git.commits` — only the branch's own
    (still-real, still-existing) commit does, from submit."""
    hive.cfg_path.write_text(
        CONFIG_YAML.replace(
            'validate_cmd: "true"',
            'validate_cmd: "true"\n  validation: conservative'
            '\n  validate: {merge: "test ! -f mr-1.2.txt"}',
        )
    )
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1", title="epic")
    fakebd.seed("mr-1.1", title="t", parent="mr-1")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: one", fname="mr-1.1.txt")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    work.merge(bead="mr-1.1", hive="myrepo", rm=False, molecule=False)
    assert len(_linkage(fakebd, "mr-1.1")) == 2  # its own branch commit + the clean merge

    fakebd.seed("mr-1.2", title="t", parent="mr-1")
    work.claim(bead="mr-1.2", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.2"), "feat: two", fname="mr-1.2.txt")
    work.submit(bead="mr-1.2", hive="myrepo")
    fakebd.approve("mr-1.2")
    after_submit = _linkage(fakebd, "mr-1.2")
    assert len(after_submit) == 1  # just its own branch commit so far

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-1.2", hive="myrepo", rm=False, molecule=False)

    # the rolled-back merge sha was never appended — linkage is unchanged from post-submit
    assert _linkage(fakebd, "mr-1.2") == after_submit


def test_submit_metadata_write_failure_warns_but_does_not_fail_submit(
    hive, fakebd, monkeypatch, capsys
):
    fakebd.seed("mr-404", title="t")
    work.claim(bead="mr-404", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-404"), "feat: x")

    def _boom(*_a, **_k):
        raise RuntimeError("simulated bd failure")

    monkeypatch.setattr(git_linkage, "record_commits", _boom)

    work.submit(bead="mr-404", hive="myrepo")  # must not raise

    err = capsys.readouterr().err
    assert "⚠" in err and "mr-404" in err
    assert fakebd.states["mr-404"]["review"] == "pending"  # submit still succeeded


def test_merge_metadata_write_failure_warns_but_does_not_fail_merge(
    hive, fakebd, monkeypatch, capsys
):
    fakebd.seed("mr-405", title="t")
    work.claim(bead="mr-405", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-405"), "feat: x")
    work.submit(bead="mr-405", hive="myrepo")
    fakebd.approve("mr-405")

    def _boom(*_a, **_k):
        raise RuntimeError("simulated bd failure")

    monkeypatch.setattr(git_linkage, "record_commits", _boom)

    work.merge(bead="mr-405", hive="myrepo", rm=False, molecule=False)  # must not raise

    err = capsys.readouterr().err
    assert "⚠" in err and "mr-405" in err
    assert fakebd.beads["mr-405"]["status"] == "closed"  # merge still succeeded


def test_group_submit_and_merge_record_linkage_on_every_member(hive, fakebd):
    """The --group path (same conceptual verb, multiple beads): `submit --group` fans the shared
    batch branch's own commits out to EVERY member; `merge --group` then appends the one shared
    `--no-ff` bubble sha onto every member too."""
    _mol_branch(hive, "mr-1")
    fakebd.seed("mr-1.1", title="a", parent="mr-1", labels=["batch:samefile"])
    fakebd.seed("mr-1.2", title="b", parent="mr-1", labels=["batch:samefile"])
    work.claim(bead="", as_="", group="mr-1.1,mr-1.2", hive="myrepo")
    wt = _batch_wt(hive, "samefile")
    _commit(wt, "feat: mr-1.1 work", fname="a.txt")
    sha1 = _head_sha(wt)
    _commit(wt, "feat: mr-1.2 work", fname="b.txt")
    sha2 = _head_sha(wt)

    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    for m in ("mr-1.1", "mr-1.2"):
        assert _linkage(fakebd, m) == [sha1, sha2]

    fakebd.resolve_review("mr-1.1")
    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    for m in ("mr-1.1", "mr-1.2"):
        recorded = _linkage(fakebd, m)
        assert recorded[:2] == [sha1, sha2]
        assert len(recorded) == 3
        assert recorded[2] not in (sha1, sha2)  # the shared merge bubble sha


def test_merge_molecule_records_the_landing_bubble_onto_the_epic(hive, fakebd):
    """The --molecule path: each child bead already recorded its own merge-commit sha when it
    landed onto the container (single-bead `_merge_bead`); the final molecule land additionally
    records the OUTER `--no-ff` bubble sha onto the epic itself, not onto the children again."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    for bid in ("mr-1.1", "mr-1.2"):
        assert len(_linkage(fakebd, bid)) == 2  # each child's own branch + child-merge commit

    work.merge(bead="mr-1", hive="myrepo", molecule=True)

    epic_shas = _linkage(fakebd, "mr-1")
    assert len(epic_shas) == 1
    bubble_sha = epic_shas[0]
    subject = _git("log", "-1", "--format=%s", bubble_sha, cwd=hive.main).stdout.strip()
    assert subject == "chore(merge): molecule mr-1"
    # the children's own linkage is untouched by the molecule land
    for bid in ("mr-1.1", "mr-1.2"):
        assert len(_linkage(fakebd, bid)) == 2


# ---- `bh work loop` --dry-run / --seat-binary wiring (bh-3xl60) --------------------------------


class _StubLocalLoop:
    """Captures exactly the kwargs `work.loop` builds `LocalLoop` with — the CLI-level seam
    under test here is the WIRING (which flag becomes which constructor argument / argv
    forcing), not `LocalLoop`'s own pass mechanics (covered in `test_localloop.py` and
    `test_localloop_int.py`)."""

    instances: list[_StubLocalLoop] = []

    def __init__(self, **kw):
        self.kwargs = kw
        self.halted = False
        self.run_calls: list[dict] = []
        type(self).instances.append(self)

    async def run(self, *, max_passes=None, on_pass=None):
        self.run_calls.append({"max_passes": max_passes})
        return []


def _seat_programs(directory: Path, names) -> Path:
    """Executable stand-ins for seat programs, so `bh work loop`'s pre-claim check finds them
    (bh-hywm7). Never run: the loop under test is a stub."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        program = directory / name
        program.write_text("#!/bin/sh\nexit 99\n")
        program.chmod(0o755)
    return directory


@pytest.fixture
def stub_localloop(monkeypatch, tmp_path):
    from beadhive import localloop

    roles = set(localloop.ROLE_FOR_ACTION.values())
    seats = _seat_programs(tmp_path / "seat-bin", [f"bh-{role}" for role in roles])
    monkeypatch.setenv("PATH", f"{seats}{os.pathsep}{os.environ.get('PATH', '')}")
    _StubLocalLoop.instances = []
    monkeypatch.setattr(localloop, "LocalLoop", _StubLocalLoop)
    return _StubLocalLoop


def test_loop_dry_run_is_wired_into_localloop_and_forces_one_pass(hive, fakebd, stub_localloop):
    work.loop(epic="mr-1", as_="", hive="myrepo", passes=0, as_json=True, dry_run=True)

    loop = stub_localloop.instances[-1]
    assert loop.kwargs["dry_run"] is True
    assert loop.run_calls == [{"max_passes": 1}], "--passes 0 must not become an infinite dry run"


def test_loop_dry_run_overrides_an_explicit_passes_count_too(hive, fakebd, stub_localloop):
    work.loop(epic="mr-1", as_="", hive="myrepo", passes=5, as_json=True, dry_run=True)

    assert stub_localloop.instances[-1].run_calls == [{"max_passes": 1}]


def test_loop_without_dry_run_passes_through_the_requested_pass_count(hive, fakebd, stub_localloop):
    work.loop(epic="mr-1", as_="", hive="myrepo", passes=3, as_json=True, dry_run=False)

    loop = stub_localloop.instances[-1]
    assert loop.kwargs["dry_run"] is False
    assert loop.run_calls == [{"max_passes": 3}]


def test_loop_seat_binary_overrides_the_configured_role_binary(
    hive, fakebd, stub_localloop, tmp_path
):
    seat = _seat_programs(tmp_path / "harness", ["stub_seat.py"]) / "stub_seat.py"
    work.loop(
        epic="mr-1",
        as_="",
        hive="myrepo",
        passes=1,
        as_json=True,
        seat_binary=str(seat),
    )

    assert stub_localloop.instances[-1].kwargs["seat_command"] == str(seat)


def test_loop_without_seat_binary_keeps_the_configured_role_binary(hive, fakebd, stub_localloop):
    work.loop(epic="mr-1", as_="", hive="myrepo", passes=1, as_json=True, seat_binary="")

    assert stub_localloop.instances[-1].kwargs["seat_command"] == "bh-{role}"


def test_baml_required_loop_consumes_descriptor_and_injects_qualified_contexts(
    hive, fakebd, stub_localloop, monkeypatch, tmp_path
):
    from beadhive import localloop, role_execution, source_descriptors

    descriptor_calls = []
    monkeypatch.setattr(
        source_descriptors,
        "resolve_named_hive_sources",
        lambda name, **kwargs: (
            descriptor_calls.append((name, kwargs))
            or SimpleNamespace(
                decision=source_descriptors.ResolutionDecision.AVAILABLE,
                reasons=(),
                descriptor=SimpleNamespace(
                    identity=SimpleNamespace(registered_identity="github/myorg/myrepo")
                ),
            )
        ),
    )

    qualified = _seat_programs(
        tmp_path / "qualified", [f"bh-{role}-codex" for role in localloop.ROLE_FOR_ACTION.values()]
    )

    def plan(role, harness, *_args, **_kwargs):
        provider = "codex"
        return SimpleNamespace(
            artifact=SimpleNamespace(
                binary=qualified / f"bh-{role}-{provider}",
                provider=provider,
                manifest_digest="sha256:" + "a" * 64,
            )
        )

    monkeypatch.setattr(role_execution, "resolve_headless_plan", plan)

    work.loop(
        epic="mr-1",
        as_="",
        hive="myrepo",
        passes=1,
        as_json=True,
        harness="codex",
        baml_required=True,
    )

    assert descriptor_calls[0][0] == "github/myorg/myrepo"
    factory = stub_localloop.instances[-1].kwargs["launch_context"]
    for role in set(localloop.ROLE_FOR_ACTION.values()):
        context = factory(role)
        assert context.command == str(qualified / f"bh-{role}-codex")
        assert context.hive == "github/myorg/myrepo"
        assert context.run_identity("mr-1.2").bead == "mr-1.2"


def test_baml_required_loop_refuses_invalid_artifact_before_loop_or_claim(
    hive, fakebd, stub_localloop, monkeypatch
):
    from beadhive import role_execution, source_descriptors

    monkeypatch.setattr(
        source_descriptors,
        "resolve_named_hive_sources",
        lambda *_a, **_kw: SimpleNamespace(
            decision=source_descriptors.ResolutionDecision.AVAILABLE,
            reasons=(),
            descriptor=SimpleNamespace(
                identity=SimpleNamespace(registered_identity="github/myorg/myrepo")
            ),
        ),
    )
    monkeypatch.setattr(
        role_execution,
        "resolve_headless_plan",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            role_execution.RoleLaunchRefused("digest_mismatch", "redacted invalid artifact")
        ),
    )

    with pytest.raises(typer.Exit):
        work.loop(
            epic="mr-1",
            as_="",
            hive="myrepo",
            passes=1,
            as_json=True,
            harness="claude",
            baml_required=True,
        )

    assert stub_localloop.instances == []
    assert not fakebd.did("update", "--claim")


def test_loop_refuses_a_missing_seat_program_before_the_loop_or_any_claim(
    hive, fakebd, stub_localloop, monkeypatch, tmp_path, capsys
):
    """GitHub issue 39 (bh-hywm7): the default `bh-{role}` with no such program on PATH. The
    loop is never built, so no pass runs: no claim, no reclaim, no worktree, no bead write."""
    monkeypatch.setenv("PATH", f"{tmp_path / 'no-seats'}{os.pathsep}/usr/bin{os.pathsep}/bin")

    with pytest.raises(typer.Exit) as exited:
        work.loop(epic="mr-1", as_="", hive="myrepo", passes=1, as_json=True)

    assert exited.value.exit_code == 1
    assert stub_localloop.instances == []
    assert not fakebd.did("update", "--claim")
    err = capsys.readouterr().err
    for role in ("dispatcher", "developer", "merger", "reviewer"):
        assert f"✗ seat_program_missing: the {role} seat program 'bh-{role}'" in err
    assert "work.dispatch.seat_command" in err and "beadhive/baml-harness" in err


@pytest.fixture
def dispatch_sink(tmp_path, monkeypatch):
    """`BH_DISPATCH_LOG_SINK` as `bh host dispatch` sets it for a loop child, with the file
    handler `impl_loop` adds removed again afterwards."""
    import logging

    sink = tmp_path / "dispatch.jsonl"
    monkeypatch.setenv("BH_DISPATCH_LOG_SINK", str(sink))
    root = logging.getLogger()
    before = list(root.handlers)
    yield sink
    for handler in [h for h in root.handlers if h not in before]:
        root.removeHandler(handler)
        handler.close()


def test_a_startup_seat_refusal_reaches_the_dispatch_sink_without_the_template(
    hive, fakebd, stub_localloop, monkeypatch, tmp_path, capsys, dispatch_sink
):
    """`bh host dispatch` discards a loop child's stderr: the refusal must be in the sink. The
    template (here a `--seat-binary` with a fake credential) appears in neither."""
    secret = "FAKESECRET-loop-7a1"
    monkeypatch.setenv("PATH", f"{tmp_path / 'no-seats'}{os.pathsep}/usr/bin{os.pathsep}/bin")

    with pytest.raises(typer.Exit):
        work.loop(
            epic="mr-1",
            as_="",
            hive="myrepo",
            passes=1,
            as_json=True,
            seat_binary=f"bh-missing-seat --api-key {secret}",
        )

    records = [json.loads(line) for line in dispatch_sink.read_text().splitlines()]
    refused = [r for r in records if r.get("event") == "seat_launch_refused"]
    assert sorted(r["role"] for r in refused) == ["developer", "dispatcher", "merger", "reviewer"]
    assert all(r["stage"] == "startup" and r["epic"] == "mr-1" for r in refused)
    assert "'bh-missing-seat'" in refused[0]["reason"]
    assert secret not in dispatch_sink.read_text()
    assert secret not in capsys.readouterr().err


def test_a_dry_run_loop_warns_about_a_missing_seat_program_and_goes_on(
    hive, fakebd, stub_localloop, monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("PATH", f"{tmp_path / 'no-seats'}{os.pathsep}/usr/bin{os.pathsep}/bin")

    work.loop(epic="mr-1", as_="", hive="myrepo", passes=1, as_json=True, dry_run=True)

    assert stub_localloop.instances[-1].run_calls == [{"max_passes": 1}]
    assert "⚠ seat_program_missing: the developer seat program 'bh-developer'" in (
        capsys.readouterr().err
    )


# ---- bh-3d3jb: phase profiles and the work.gate.model switch (attest-keys ADR 3.2/3.3) -----


def _enable_gate(hive, gate: str, drift_check: str | None = '"true"'):
    """Add a `work.gate` flow mapping (and optionally `work.attest.drift_check`) to the catalog
    `_enable_test_attest_catalog` wrote."""
    drift = f"    drift_check: {drift_check}\n" if drift_check is not None else ""
    text = hive.cfg_path.read_text().replace(
        "  attest:\n", f"  gate: {gate}\n  attest:\n{drift}", 1
    )
    hive.cfg_path.write_text(text)
    config_store.clear_load_cache()


_FAST_CHECK = "{model: keys, profiles: {check: fast}, subsets: {fast: [alpha]}}"


def _phase_spy(monkeypatch) -> list:
    """Record (phase, main_gate, legacy_cmd) for every selective run, then run it for real."""
    seen: list = []
    real = selective_validation.run

    def spy(*args, **kwargs):
        seen.append((kwargs.get("phase"), kwargs.get("main_gate", False), kwargs.get("legacy_cmd")))
        return real(*args, **kwargs)

    monkeypatch.setattr(selective_validation, "run", spy)
    return seen


def test_keys_model_check_fast_profile_runs_only_the_subset(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    _enable_test_attest_catalog(hive, log)
    _enable_gate(hive, _FAST_CHECK)
    fakebd.seed("mr-301", title="t")
    work.claim(bead="mr-301", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-301"), "feat: the change")
    capsys.readouterr()

    work.check(bead="mr-301", hive="myrepo")

    assert log.read_text().splitlines() == ["alpha"]
    out = capsys.readouterr().out
    assert "alpha: ran green" in out
    assert "beta: not required by check" in out
    assert "paused: DISABLED" in out


def test_keys_model_submit_without_a_profile_still_runs_every_key(hive, fakebd, tmp_path):
    """Only `check` names a subset; `submit` falls back to `default`, itself `all`."""
    log = tmp_path / "attest.log"
    _enable_test_attest_catalog(hive, log)
    _enable_gate(hive, _FAST_CHECK)
    fakebd.seed("mr-302", title="t")
    work.claim(bead="mr-302", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-302"), "feat: the change")

    work.check(bead="mr-302", hive="myrepo")
    work.submit(bead="mr-302", hive="myrepo")

    assert log.read_text().splitlines() == ["alpha", "beta"]  # alpha reused, beta ran


def test_legacy_model_ignores_profiles_and_runs_every_key(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    _enable_test_attest_catalog(hive, log)
    _enable_gate(hive, "{profiles: {check: fast}, subsets: {fast: [alpha]}}", drift_check=None)
    fakebd.seed("mr-303", title="t")
    work.claim(bead="mr-303", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-303"), "feat: the change")
    capsys.readouterr()

    work.check(bead="mr-303", hive="myrepo")

    assert log.read_text().splitlines() == ["alpha", "beta"]
    assert "not required by" not in capsys.readouterr().out


def test_keys_model_drift_runs_the_legacy_command_and_records_no_key_proof(
    hive, fakebd, tmp_path, capsys
):
    log = tmp_path / "attest.log"
    _enable_test_attest_catalog(hive, log)
    _enable_gate(hive, _FAST_CHECK, drift_check='"false"')
    legacy = json.dumps(f"sh -c 'echo legacy >> {log}'")
    hive.cfg_path.write_text(
        hive.cfg_path.read_text().replace('  validate_cmd: "true"\n', f"  validate_cmd: {legacy}\n")
    )
    config_store.clear_load_cache()
    fakebd.seed("mr-304", title="t")
    work.claim(bead="mr-304", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-304"), "feat: the change")
    capsys.readouterr()

    work.check(bead="mr-304", hive="myrepo")

    assert log.read_text().splitlines() == ["legacy"]
    captured = capsys.readouterr()
    assert "attest catalog drift" in captured.out + captured.err
    cfg = config.load()
    entry, _main, target, _branch = worktree.locate(cfg, "myrepo", "mr-304")
    sha = worktree.head_full_sha(target)
    keys = selective_validation.attest_keys(selective_validation.config.attest_config(cfg, entry))
    for key in keys:
        verdict = validation_ledger.key_verdict(entry, sha, key, cfg=cfg)
        assert verdict.state == validation_ledger.KeyVerdictState.ABSENT


def test_single_bead_call_sites_pass_their_phase(hive, fakebd, tmp_path, monkeypatch):
    _enable_test_attest_catalog(hive, tmp_path / "attest.log")
    seen = _phase_spy(monkeypatch)
    fakebd.seed("mr-305", title="t")
    work.claim(bead="mr-305", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-305"), "feat: the change")

    work.check(bead="mr-305", hive="myrepo")
    work.submit(bead="mr-305", hive="myrepo")
    work.review(bead="mr-305", run_validate=True, demo=False, view=["log"], hive="myrepo")
    fakebd.resolve_review("mr-305")
    work.merge(bead="mr-305", hive="myrepo", rm=False, molecule=False)

    assert [(phase, main_gate) for phase, main_gate, _cmd in seen] == [
        ("check", False),
        ("submit", False),
        ("review", False),
        ("merge", True),  # onto the integration branch: merge-main resolves first, as today
    ]
    assert all(cmd == "true" for _phase, _main, cmd in seen)  # each site's legacy command


def test_batch_and_molecule_call_sites_pass_their_phase(hive, fakebd, tmp_path, monkeypatch):
    _enable_test_attest_catalog(hive, tmp_path / "attest.log")
    seen = _phase_spy(monkeypatch)
    fakebd.seed("mr-1", title="epic", issue_type="epic")
    _claim_and_commit_batch(hive, fakebd)

    work.submit(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    fakebd.resolve_review("mr-1.1")
    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")
    work.finish(epic="mr-1", hive="myrepo")

    assert [(phase, main_gate) for phase, main_gate, _cmd in seen] == [
        ("submit", False),
        ("merge", False),
        ("molecule", False),
    ]


def test_keys_model_merge_main_profile_wins_onto_main(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    _enable_test_attest_catalog(hive, log)
    _enable_gate(
        hive,
        "{model: keys, profiles: {merge: [alpha], merge-main: [beta], submit: [alpha]}}",
    )
    fakebd.seed("mr-306", title="t")
    work.claim(bead="mr-306", as_="", hive="myrepo")
    _commit(_wt(hive, "mr-306"), "feat: the change")
    work.submit(bead="mr-306", hive="myrepo")
    fakebd.resolve_review("mr-306")
    capsys.readouterr()

    work.merge(bead="mr-306", hive="myrepo", rm=False, molecule=False)

    out = capsys.readouterr().out
    assert "alpha: not required by merge" in out
    assert "beta: " in out and "beta: not required" not in out


# ---- advisory remote-run records (bh-euyxw3) ------------------------------------------------

_ADVISORY_RUN_URL = "https://github.com/example/example/actions/runs/1"


def _red_advisory(hive, rev, key="stateful"):
    """Store a RED advisory remote-run record (bh-euyxw3) for ``rev``'s tree."""
    tree = _git("rev-parse", f"{rev}^{{tree}}", cwd=hive.main).stdout.strip()
    report = hive.root / f"advisory-{key}.xml"
    report.write_text(
        '<testsuite><testcase name="a"><failure message="boom"/></testcase></testsuite>'
    )
    verdict = {
        "schema": 1,
        "tree": tree,
        "sha": _git("rev-parse", rev, cwd=hive.main).stdout.strip(),
        "key": key,
        "backend": "gh-actions",
        "run_url": _ADVISORY_RUN_URL,
        "wall_seconds": 1.0,
        "outcome": "fail",
        "exit_code": 1,
    }
    validation_records.ingest_advisory(hive.main, verdict, [report])


def test_show_warns_about_a_red_advisory_record_and_still_exits_zero(hive, fakebd, capsys):
    """bh-euyxw3: a red remote run is one warning line naming the key and run URL, no refusal."""
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1"), "feat: the change")
    _red_advisory(hive, "wt/bead/issue/mr-1")
    capsys.readouterr()

    work.show(bead="mr-1", view=["log"], json_out=False, hive="myrepo")

    out = capsys.readouterr().out
    [line] = [row for row in out.splitlines() if "advisory" in row]
    assert line.startswith("⚠ advisory stateful: FAIL")
    assert _ADVISORY_RUN_URL in line


def test_finish_preflight_warns_about_a_red_advisory_record_and_still_lands(hive, fakebd, capsys):
    """bh-euyxw3: advisory remote runs are a preflight warning line, never a finish refusal."""
    _restored_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    _red_advisory(hive, "wt/bead/epic/mr-1", key="unit")
    capsys.readouterr()

    work.finish(epic="mr-1", hive="myrepo")

    err = capsys.readouterr().err
    [line] = [row for row in err.splitlines() if "advisory" in row]
    assert line.startswith("⚠ advisory unit: FAIL") and _ADVISORY_RUN_URL in line
    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert (
        _git("log", "-1", "--format=%s", cwd=hive.main).stdout.strip()
        == "chore(merge): molecule mr-1"
    )
