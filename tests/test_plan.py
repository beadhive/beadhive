"""`ws plan` self-checks — the mount point plus the `file` compiler (spec → swarm).

Two layers:
  * skeleton smoke-tests — the module/Typer app import and `ws plan --help` mount;
  * `file` tests — a real git hive under $GIT_WORKSPACE (so the identity triplet resolves
    for real) with `bd` faked by patching `ws.plan.run` (the module's only subprocess seam,
    mirroring tests/test_work.py's FakeBd). `create --silent` returns a synthetic id so the
    handle→id mapping + `--deps` wiring are exercised end to end.
"""

from __future__ import annotations

import json
import os
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import typer
from typer.testing import CliRunner

from beadhive import bd as bd_mod
from beadhive import plan, plan_filing, state
from beadhive.cli import app
from beadhive.run import run as real_run
from beadhive_beads_client import BeadsSession, ExpectedContext, RemoteEndpoint

_runner = CliRunner()

_CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
_CP = namedtuple("CP", "returncode stdout stderr")

CONFIG_YAML = """\
providers: [github]
work:
  beads: {route: "api+cli-fallback"}  # FakeBd-backed: opt into the bd route (bh-m36pc)
managed_repos:
  - {provider: github, org: myorg, repo: myrepo, prefix: mr, kind: personal}
dimensions:
  model: {values: [opus, sonnet, haiku]}
  harness: {values: [claude, codex]}
  component: {description: open dim}
"""


# ---- import / attribute -------------------------------------------------


def test_plan_app_exists():
    """plan.app is a Typer instance (not None, not a plain function)."""
    import typer

    assert isinstance(plan.app, typer.Typer)


def test_plan_bd_helpers_exist():
    """The bd seam is hoisted to bd.py — plan carries no private _bd / _bd_json copy."""
    from beadhive import bd as bd_mod

    assert callable(bd_mod.run)
    assert callable(bd_mod.json)
    assert not hasattr(plan, "_bd")  # removed — use bd.run directly
    assert not hasattr(plan, "_bd_json")  # removed — use bd.json directly


# ---- CLI mount ----------------------------------------------------------


def test_ws_plan_help():
    """`ws plan --help` exits 0 and mentions the planning-plane description."""
    result = _runner.invoke(app, ["plan", "--help"])
    assert result.exit_code == 0, result.output
    assert "plan" in result.output.lower()


def test_ws_help_lists_plan():
    """`ws --help` output lists `plan` in the Workspace panel."""
    result = _runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    assert "plan" in result.output


def test_ws_plan_no_args_shows_help():
    """`ws plan` with no subcommand shows help (no_args_is_help=True).

    Typer's no_args_is_help exits 2 via CliRunner (same as --help on an empty
    sub-app); the important thing is that help text is rendered, not an error.
    """
    result = _runner.invoke(app, ["plan"])
    # no_args_is_help renders the help panel — check the text, not the exit code
    assert "plan" in result.output.lower()
    assert "Usage" in result.output


# ---- file: fixtures + fake bd -------------------------------------------


def _git(*args, cwd):
    return real_run(["git", *args], cwd=str(cwd), check=True, capture=True, env=_CLEAN_ENV)


class FakeBd:
    """Stand-in for `bd`: records calls, hands `create --silent` a synthetic id, and delegates
    non-`bd` invocations (e.g. the identity-triplet `git`) to the real runner."""

    def __init__(self):
        self.calls = []  # (actor, [args]) for every bd call
        self.created = []  # (new_id, [create-args]) in creation order
        self._n = 0

    def __call__(
        self, cmd, *, check=True, capture=False, env=None, cwd=None, text_input=None, timeout=None
    ):
        if not cmd or cmd[0] != "bd":
            return real_run(
                cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input
            )
        args = cmd[1:]
        actor = None
        while args and args[0] in ("-C", "--actor"):
            if args[0] == "--actor":
                actor = args[1]
            args = args[2:]
        self.calls.append((actor, args))
        if args and args[0] == "create":
            self._n += 1
            new_id = f"mr-{self._n}"
            self.created.append((new_id, args[1:]))
            return _CP(0, new_id + "\n", "")
        return _CP(0, "", "")

    def did(self, *needles):
        """True iff some recorded call's args contain all needle tokens."""
        return any(all(n in args for n in needles) for _actor, args in self.calls)

    def create_args(self, *, title):
        """The create-arg list for the issue whose title positional matches `title`."""
        for _id, args in self.created:
            if args and args[0] == title:
                return args
        return None


@pytest.fixture
def hive(tmp_path, monkeypatch):
    ws_root = tmp_path / "ws"
    main = ws_root / "github" / "myorg" / "myrepo"
    main.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=main)
    _git("config", "user.email", "human@example.com", cwd=main)
    _git("config", "user.name", "human", cwd=main)
    # An initial commit so the `main` ref exists for the hive clone.
    _git("commit", "--allow-empty", "-m", "init", cwd=main)

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(CONFIG_YAML)
    monkeypatch.setenv("GIT_WORKSPACE", str(ws_root))
    monkeypatch.setenv("WS_CONFIG", str(cfg_path))
    monkeypatch.setenv("WS_HOME", str(tmp_path / "wshome"))
    monkeypatch.delenv("WS_CREW", raising=False)
    return SimpleNamespace(main=main, tmp=tmp_path)


@pytest.fixture
def fakebd(monkeypatch):
    fb = FakeBd()
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    # bd.json uses ws.bd.run — patch it so bd.json calls (show/list/swarm/gate reads)
    # go through the same fake instead of hitting the real bd binary.
    monkeypatch.setattr(bd_mod, "_run", fb)
    return fb


def _write_spec(hive) -> Path:
    """A small valid molecule: epic + root issue 'a' + dependent issue 'b' (deps: [a])."""
    spec = hive.tmp / "mol.yaml"
    spec.write_text(
        "epic:\n"
        "  title: Add widgets\n"
        "  description: why\n"
        "  design: arch\n"
        "issues:\n"
        "  - handle: a\n"
        "    title: scaffold\n"
        "    type: feature\n"
        "    priority: 1\n"
        "    acceptance: module exists\n"
        "    design: des-a\n"
        "    component: runtime\n"
        "    deps: []\n"
        "  - handle: b\n"
        "    title: wire it\n"
        "    type: task\n"
        "    acceptance: wired up\n"
        "    deps: [a]\n"
    )
    return spec


# ---- file: dry-run creates nothing --------------------------------------


def test_file_dry_run_creates_nothing(hive, fakebd):
    spec = _write_spec(hive)
    result = _runner.invoke(app, ["plan", "file", str(spec), "--dry-run", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "complexity epic: MEDIUM" in result.output
    assert "complexity a: MEDIUM" in result.output
    assert "score=0.000" in result.output
    assert "source=beadhive/bifrost-compatible-local@" in result.output
    assert "provenance=inferred" in result.output
    assert fakebd.calls == []  # no bd subprocess at all → nothing mutated
    assert fakebd.created == []


def test_file_dry_run_save_writes_spec(hive, fakebd):
    spec = _write_spec(hive)
    out = hive.tmp / "audit" / "saved.yaml"
    plan.file(spec=str(spec), dry_run=True, save=str(out), hive="myrepo")
    assert out.exists()
    assert "Add widgets" in out.read_text()
    assert fakebd.calls == []  # --save on a dry-run still makes no bd calls


def test_file_invalid_spec_aborts(hive, fakebd):
    bad = hive.tmp / "bad.yaml"
    bad.write_text("epic: {title: E}\nissues:\n  - {handle: a, title: t}\n")  # missing acceptance
    with pytest.raises(typer.Exit):
        plan.file(spec=str(bad), dry_run=False, save="", hive="myrepo")
    assert fakebd.created == []  # validation fails before any create


# ---- file: real run wires epic + children + deps + labels + gate + state -


def test_file_creates_full_swarm(hive, fakebd):
    spec = _write_spec(hive)
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")

    # epic first, then issues in dependency order (a before b) → mr-1, mr-2, mr-3
    epic_args = fakebd.create_args(title="Add widgets")
    assert epic_args is not None
    assert "--type" in epic_args and epic_args[epic_args.index("--type") + 1] == "epic"
    assert any("complexity:MEDIUM" in tok for tok in epic_args)
    assert fakebd.created[0][0] == "mr-1"  # epic is the first create

    # identity triplet injected onto every issue; --parent is NOT used (bh-sy36q.2: the
    # epic-parent edge is now an explicit `dep add ... -t parent-child` item, not `bd create
    # --parent`, so preview and apply share the exact BatchApply-compiled lowering)
    triplet = "provider:github,org:myorg,repo:myrepo"
    a_args = fakebd.create_args(title="scaffold")
    assert "--parent" not in a_args
    assert "--acceptance" in a_args  # accuracy field carried (--graph drops it; per-issue keeps)
    assert any(triplet in tok and "component:runtime" in tok for tok in a_args)
    assert any("complexity:MEDIUM" in tok for tok in a_args)

    # dependent issue b carries no --deps flag either; the blocks edge is a separate dep add
    b_args = fakebd.create_args(title="wire it")
    assert "--deps" not in b_args
    assert any("complexity:MEDIUM" in tok for tok in b_args)

    # every issue-to-epic ownership edge + the declared dependency, wired as explicit dep adds
    assert fakebd.did("dep", "add", "mr-2", "mr-1", "-t", "parent-child")  # a -> epic
    assert fakebd.did("dep", "add", "mr-3", "mr-1", "-t", "parent-child")  # b -> epic
    assert fakebd.did("dep", "add", "mr-3", "mr-2", "-t", "blocks")  # b -> a (declared dep)

    # swarm built on the epic; kickoff gate blocks the ROOT (a=mr-2), not the dependent
    assert fakebd.did("swarm", "create", "mr-1")
    assert fakebd.did("gate", "create", "--blocks", "mr-2")
    assert not fakebd.did("gate", "create", "--blocks", "mr-3")
    assert fakebd.did("set-state", "mr-1", "kickoff=pending")


def _priority_of(args):
    flag = "--priority" if "--priority" in args else "-p"
    return args[args.index(flag) + 1] if flag in args else None


@pytest.mark.parametrize("declared", ["0", "2", "4"])
def test_file_carries_the_epics_declared_priority_and_leaves_children(hive, fakebd, declared):
    """epic.priority reaches `bd create` (P0 included); child priorities are untouched."""
    spec = _write_spec(hive)
    spec.write_text(
        spec.read_text().replace("  design: arch\n", f"  design: arch\n  priority: {declared}\n", 1)
    )
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")
    assert _priority_of(fakebd.create_args(title="Add widgets")) == declared
    assert _priority_of(fakebd.create_args(title="scaffold")) == "1"
    assert _priority_of(fakebd.create_args(title="wire it")) is None


def test_file_defaults_an_omitted_epic_priority_to_p2_not_p0(hive, fakebd):
    spec = _write_spec(hive)  # the epic declares no priority
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")
    assert _priority_of(fakebd.create_args(title="Add widgets")) == "2"


def test_file_preserves_explicit_complexity_label(hive, fakebd):
    spec = _write_spec(hive)
    text = spec.read_text().replace(
        "    component: runtime\n", "    complexity: REASONING\n    component: runtime\n"
    )
    spec.write_text(text)

    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")

    a_args = fakebd.create_args(title="scaffold")
    label_arg = a_args[a_args.index("-l") + 1]
    assert "complexity:REASONING" in label_arg
    assert "complexity:MEDIUM" not in label_arg


def test_file_preserves_explicit_epic_complexity_label(hive, fakebd):
    spec = _write_spec(hive)
    spec.write_text(
        spec.read_text().replace("  design: arch\n", "  design: arch\n  complexity: COMPLEX\n")
    )

    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")

    epic_args = fakebd.create_args(title="Add widgets")
    label_arg = epic_args[epic_args.index("-l") + 1]
    assert "complexity:COMPLEX" in label_arg
    assert "complexity:MEDIUM" not in label_arg


def test_check_displays_explicit_complexity_provenance(hive):
    spec = _write_spec(hive)
    spec.write_text(
        spec.read_text().replace(
            "    component: runtime\n", "    complexity: REASONING\n    component: runtime\n"
        )
    )

    result = _runner.invoke(app, ["plan", "check", str(spec), "--hive", "myrepo"])

    assert result.exit_code == 0, result.output
    assert "complexity a: REASONING score=" in result.output
    assert "source=beadhive/bifrost-compatible-local@" in result.output
    assert "provenance=explicit" in result.output


def test_compiler_uses_only_stable_bead_text_for_inferred_complexity():
    base = {
        "epic": {"title": "E"},
        "issues": [
            {
                "handle": "a",
                "type": "feature",
                "title": "Implement a Python function and unit test",
                "acceptance": "The unit test passes",
                "status": "open",
                "labels": ["model:first"],
            }
        ],
    }
    changed_operations = {
        "epic": {"title": "E"},
        "issues": [
            {
                **base["issues"][0],
                "status": "closed",
                "labels": ["model:second", "size:xl"],
                "assignee": "someone-else",
            }
        ],
    }

    plan.compile_complexity_labels(base)
    plan.compile_complexity_labels(changed_operations)

    assert base["issues"][0]["complexity"] == "MEDIUM"
    assert changed_operations["issues"][0]["complexity"] == "MEDIUM"


def test_file_carries_batch_membership_to_filed_beads(hive, fakebd):
    """A batch:<group> declared in the spec lands as a label on the filed bead."""
    spec = hive.tmp / "batch.yaml"
    spec.write_text(
        "epic:\n"
        "  title: Add widgets\n"
        "issues:\n"
        "  - handle: a\n"
        "    title: scaffold\n"
        "    acceptance: exists\n"
        "    component: runtime\n"
        "    batch: same-file\n"
        "    deps: []\n"
        "  - handle: b\n"
        "    title: extend\n"
        "    acceptance: works\n"
        "    component: runtime\n"
        "    batch: same-file\n"
        "    deps: [a]\n"
    )
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")
    a_args = fakebd.create_args(title="scaffold")
    assert any("batch:same-file" in tok for tok in a_args)
    b_args = fakebd.create_args(title="extend")
    assert any("batch:same-file" in tok for tok in b_args)


# ---- file: spike molecule — tag:spike / tag:decision, zero label add calls (bh-0a6g) -------


def _write_spike_spec(hive) -> Path:
    """A minimal but conformant spike molecule: epic tag:spike, two independent spike beads
    tag:spike, and a decision bead tag:decision depending on both (mirrors the real-world shape
    of bh-vxxw / bh-i6jp)."""
    spec = hive.tmp / "spike.yaml"
    spec.write_text(
        "epic:\n"
        "  title: 'SPIKE: can we do the thing?'\n"
        "  tag: spike\n"
        "issues:\n"
        "  - handle: spike-a\n"
        "    title: spike question A\n"
        "    type: task\n"
        "    acceptance: docs/spikes/spike-a.md exists with a verdict\n"
        "    tag: spike\n"
        "    deps: []\n"
        "  - handle: spike-b\n"
        "    title: spike question B\n"
        "    type: task\n"
        "    acceptance: docs/spikes/spike-b.md exists with a verdict\n"
        "    tag: spike\n"
        "    deps: []\n"
        "  - handle: decide\n"
        "    title: render the verdict\n"
        "    type: task\n"
        "    acceptance: decision bead closed with GO or NO-GO\n"
        "    tag: decision\n"
        "    deps: [spike-a, spike-b]\n"
    )
    return spec


def test_file_spike_molecule_labels_land_with_zero_manual_calls(hive, fakebd):
    """The whole point of bh-0a6g: `bh plan file` alone produces a fully conformant spike
    molecule — spike beads tag:spike, decision bead tag:decision, spike epic also tag:spike —
    with no `bd label add` call anywhere in the fake's recorded calls (there is no such verb;
    every label rides in on `create -l`)."""
    plan.file(spec=str(_write_spike_spec(hive)), dry_run=False, save="", hive="myrepo")

    epic_args = fakebd.create_args(title="SPIKE: can we do the thing?")
    assert any("tag:spike" in tok for tok in epic_args)

    spike_a_args = fakebd.create_args(title="spike question A")
    assert any("tag:spike" in tok for tok in spike_a_args)
    spike_b_args = fakebd.create_args(title="spike question B")
    assert any("tag:spike" in tok for tok in spike_b_args)

    decide_args = fakebd.create_args(title="render the verdict")
    assert any("tag:decision" in tok for tok in decide_args)
    assert not any("tag:spike" in tok for tok in decide_args)

    # bh-sy36q.2: filing no longer creates a child with `bd create --parent` at all (the
    # epic-parent edge is a separate `dep add ... -t parent-child` item) — so there is no
    # `--parent`-driven label inheritance left to opt out of; each child's label set is already
    # the full authoritative one `create -l` carries.
    for child_args in (spike_a_args, spike_b_args, decide_args):
        assert "--parent" not in child_args
        assert "--no-inherit-labels" not in child_args

    # No manual label-fixup call of any kind rode along — every label was carried by `create`.
    assert not any(args[:2] == ["label", "add"] for _actor, args in fakebd.calls)


def test_file_save_writes_spec(hive, fakebd):
    spec = _write_spec(hive)
    out = hive.tmp / "saved.yaml"
    plan.file(spec=str(spec), dry_run=False, save=str(out), hive="myrepo")
    assert out.exists() and "Add widgets" in out.read_text()


# ---- release-hold gate (bh-k2j8.5): file-time hard block on release:breaking ----

_RELEASE_CONFIG = CONFIG_YAML + "release:\n  enforce_hold: true\n"


def _write_breaking_spec(hive) -> Path:
    """A molecule with one release:breaking root bead 'a' and a release:feature dependent 'b'."""
    spec = hive.tmp / "breaking.yaml"
    spec.write_text(
        "epic:\n"
        "  title: Ship v2\n"
        "issues:\n"
        "  - handle: a\n"
        "    title: break the api\n"
        "    acceptance: api changed\n"
        "    component: runtime\n"
        "    release: breaking\n"
        "    deps: []\n"
        "  - handle: b\n"
        "    title: follow up\n"
        "    acceptance: works\n"
        "    component: runtime\n"
        "    release: feature\n"
        "    deps: [a]\n"
    )
    return spec


def _release_hold_blocks(fakebd) -> list[str]:
    """The bead ids a `release-hold:` gate was opened against (reason carries the marker)."""
    out = []
    for _actor, args in fakebd.calls:
        if args[:2] == ["gate", "create"] and any("release-hold:" in a for a in args):
            out.append(args[args.index("--blocks") + 1])
    return out


def test_file_opens_release_hold_gate_when_enforce_hold_on(hive, fakebd):
    """enforce_hold: true → a release-hold: gate blocks the release:breaking bead (and only it)."""
    # Arrange: config opts into enforce_hold; spec has one breaking bead + one feature bead.
    (hive.tmp / "config.yaml").write_text(_RELEASE_CONFIG)
    spec = _write_breaking_spec(hive)
    # Act
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")
    # Assert: 'a' (release:breaking) = mr-2 gets held; 'b' (release:feature) = mr-3 does not.
    assert _release_hold_blocks(fakebd) == ["mr-2"]


def test_file_no_release_hold_gate_when_enforce_hold_off(hive, fakebd):
    """Default config (no enforce_hold) → NO release-hold: gate, even on a breaking bead."""
    # Arrange: stock config leaves enforce_hold at its false default.
    spec = _write_breaking_spec(hive)
    # Act
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")
    # Assert
    assert _release_hold_blocks(fakebd) == []


# ---- file: the api-ready BatchApply route (bh-sy36q.2) --------------------
#
# Everything above exercises the CLI-compatibility fallback (this hive has no supervised Beads
# service, so `plan_filing._filer` always selects it) — proven package-locally against the exact
# BatchApply compiler output in packages/beadhive-core/tests/test_core_planning_policy.py. What
# ISN'T proven there is that the shell actually selects the api-ready route when a session opens,
# and composes it with the SAME CliPlanningGates convention calls the CLI route uses — that is
# what this one test covers (composition/integration coverage, not the compiler's own logic).


class _BatchApplyService:
    """Mints sequential ids for every create item and echoes a well-formed response, so the
    shell's route-selection plumbing (not the compiler) is what's under test here."""

    def __init__(self):
        self.next_id = 1
        self.requests = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/v0/beads/context":
            return httpx.Response(
                200,
                json={
                    "api_version": "v0",
                    "bd_version": "1.3.4",
                    "schema_version": 1,
                    "backend": "dolt",
                    "dolt_mode": "server",
                    "database": "bh",
                    "project_id": "proj",
                    "capabilities": sorted(plan_filing._core().PLANNING_CAPABILITIES),
                },
            )
        if path == "/v0/beads/ready":
            return httpx.Response(200, json={"items": [], "has_more": False})
        assert path == "/v0/beads/issues:batchApply"
        body = json.loads(request.content or b"{}")
        self.requests.append(body)
        keys: dict[str, str] = {}
        items = []
        for item in body["items"]:
            if item["kind"] == "create":
                new_id = f"bh-{self.next_id}"
                self.next_id += 1
                if "key" in item["create"]:
                    keys[item["create"]["key"]] = new_id
                items.append(
                    {"kind": "create", "issue_id": new_id, "changed": True, "revision": "1"}
                )
            else:
                items.append(
                    {
                        "kind": "dep_add",
                        "issue_id": "n/a",
                        "changed": True,
                        "revision": "0",
                        "depends_on_id": "n/a",
                    }
                )
        return httpx.Response(200, json={"keys": keys, "items": items})


def test_file_selects_the_api_ready_route_when_the_session_opens(hive, fakebd, monkeypatch):
    """When the hive's Beads service CAN be reached, filing submits ONE BatchApply request over
    it instead of the CLI-compatibility per-issue walk — the gate/kickoff/swarm conventions still
    go through the same `bd` route either way (`CliPlanningGates`, unaffected by which filer
    route was selected)."""
    service = _BatchApplyService()
    session = BeadsSession(
        RemoteEndpoint("http://127.0.0.1:8080"),
        ExpectedContext(
            "proj", "bh", required_capabilities=plan_filing._core().PLANNING_CAPABILITIES
        ),
        transport=httpx.MockTransport(service.handle),
    )
    monkeypatch.setattr(plan_filing, "session_factory", lambda main, entry: session)

    spec = _write_spec(hive)
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")

    assert len(service.requests) == 1  # the whole molecule in one request
    kinds = [item["kind"] for item in service.requests[0]["items"]]
    assert kinds.count("create") == 3  # epic + 2 issues
    assert kinds.count("dep_add") == 3  # 2 parent-child + 1 declared "blocks"
    assert not fakebd.created  # no `bd create` at all — the API route did every create
    # Gates/kickoff/swarm are still the named CLI route, over the bead ids BatchApply minted.
    assert fakebd.did("swarm", "create", "bh-1")
    assert fakebd.did("set-state", "bh-1", "kickoff=pending")


# ---- adopt: file-time report↔epic linking + provenance survival ------------
#
# The planning-plane ADOPT path (bead). A frame carries `adopts` + native
# provenance on its epic; `ws plan file` births the epic (carrying provenance) and links each
# originating report as CHILD-OF the epic — report depends-on epic, so the epic OWNS/blocks the
# report and the report is NEVER a blocker of the epic (the crux invariant, unit-tested below).


class FakeBdAdopt(FakeBd):
    """Extends FakeBd with `bd import - --json` support (returns a created id like create), so the
    provenance-carrying epic can be born via import. Every other verb (create/dep/gate/…) flows
    through the base fake and is recorded for assertion."""

    def __init__(self):
        super().__init__()
        self.imported = []  # (new_id, stdin-json) for every import call

    def __call__(
        self, cmd, *, check=True, capture=False, env=None, cwd=None, text_input=None, timeout=None
    ):
        if cmd and cmd[0] == "bd":
            args = list(cmd[1:])
            while args and args[0] in ("-C", "--actor"):
                args = args[2:]
            if args and args[0] == "import":
                self.calls.append((None, args))
                self._n += 1
                new_id = f"mr-{self._n}"
                self.imported.append((new_id, text_input))
                return _CP(0, json.dumps({"created": 1, "ids": [new_id]}) + "\n", "")
        return super().__call__(
            cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input
        )


def _dep_add_args(fb, source="rep-1"):
    """The positional args of the `bd dep add <source> …` call naming `source` as the dependent
    (order carries the edge DIRECTION: `dep add <dependent> <depended-on>`), or None.

    bh-sy36q.2: filing now issues one `dep add` per issue-to-epic ownership edge and per declared
    dependency too (previously only the adopted-report link used `dep add` at all — every other
    edge rode in on `bd create --parent`/`--deps`), so a caller must name which edge it wants
    rather than assume the first `dep add` recorded is the report link."""
    for _actor, args in fb.calls:
        if args[:2] == ["dep", "add"] and len(args) > 2 and args[2] == source:
            return args
    return None


def _write_adopt_spec(hive, *, report="rep-1", source_system="github", external_ref="gh-9"):
    """A minimal ADOPTED frame fleshed with one issue: epic carries `adopts` + optional native
    provenance, plus one root work issue so the molecule is fileable."""
    lines = [
        "epic:",
        "  title: Adopt widget bug",
        "  description: from report",
        f"  adopts: [{report}]",
    ]
    if source_system:
        lines.append(f"  source_system: {source_system}")
    if external_ref:
        lines.append(f"  external_ref: {external_ref}")
    lines += [
        "issues:",
        "  - handle: a",
        "    title: fix it",
        "    acceptance: fixed",
        "    component: runtime",
        "    deps: []",
    ]
    spec = hive.tmp / "adopt.yaml"
    spec.write_text("\n".join(lines) + "\n")
    return spec


def test_file_adopted_epic_births_with_provenance(hive, monkeypatch):
    """Provenance survives onto the epic: with source_system set, the epic is BORN via `bd import`
    (the only way to set source_system) carrying both source_system and external_ref."""
    fb = FakeBdAdopt()
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    plan.file(
        spec=str(_write_adopt_spec(hive, report="rep-1")), dry_run=False, save="", hive="myrepo"
    )

    assert fb.imported, "provenance-carrying epic must be born via bd import"
    record = json.loads(fb.imported[0][1])
    assert record["issue_type"] == "epic"
    assert record["source_system"] == "github"
    assert record["external_ref"] == "gh-9"
    # identity triplet rode onto the imported epic as INDIVIDUAL labels (not one comma-joined blob)
    assert "provider:github" in record["labels"]


def test_file_adopted_report_is_child_of_epic_correct_direction(hive, monkeypatch):
    """THE CRUX: the report links as CHILD-OF the epic — `bd dep add <report> <epic> -t
    parent-child`, i.e. the REPORT depends-on the epic. The report must NEVER be wired as a
    blocker/dependency of the epic (that would wrongly gate the molecule on an open report)."""
    fb = FakeBdAdopt()
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    plan.file(
        spec=str(_write_adopt_spec(hive, report="rep-1")), dry_run=False, save="", hive="myrepo"
    )

    epic_id = "mr-1"  # the imported epic is the first created id
    # Correct direction (POSITION carries direction — `dep add <dependent> <depended-on>`):
    # report first, epic second. The report DEPENDS-ON the epic (child-of), so it can never gate it.
    assert _dep_add_args(fb) == ["dep", "add", "rep-1", epic_id, "-t", "parent-child"]
    # Every dep-add edge must keep the report on the DEPENDENT side and the epic on the depended-on
    # side — the epic is NEVER made to depend-on / be-blocked-by the report.
    dep_adds = [args for _actor, args in fb.calls if args[:2] == ["dep", "add"]]
    for args in dep_adds:
        assert not (args[2] == epic_id and epic_id != "rep-1"), (
            f"epic must not depend-on report: {args}"
        )
    # No blocking-edge form is used to wire the report to the epic (bd forbids epic↔task blocks).
    assert not any("--blocks" in args for _actor, args in fb.calls if args and args[0] == "dep")


def test_file_adopted_external_ref_only_uses_create_not_import(hive, monkeypatch):
    """A born-native report with only external_ref (no source_system) does NOT force an import: the
    epic is `bd create`-d carrying `--external-ref`, and the report still links child-of the epic.
    """
    fb = FakeBdAdopt()
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    spec = _write_adopt_spec(hive, report="rep-1", source_system="", external_ref="gh-9")
    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")

    assert not fb.imported, "no source_system ⇒ no import birth needed"
    epic_args = fb.create_args(title="Adopt widget bug")
    assert "--external-ref" in epic_args
    assert epic_args[epic_args.index("--external-ref") + 1] == "gh-9"
    assert _dep_add_args(fb) == ["dep", "add", "rep-1", "mr-1", "-t", "parent-child"]


def test_file_non_adopted_molecule_makes_no_dep_or_import(hive, monkeypatch):
    """Regression guard: a plain (non-adopted) molecule takes NEITHER the import nor the dep-link
    path — the adopt wiring is inert unless the spec declares `adopts`."""
    fb = FakeBdAdopt()
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    plan.file(spec=str(_write_spec(hive)), dry_run=False, save="", hive="myrepo")
    assert not fb.imported
    assert _dep_add_args(fb) is None


def test_file_a_tracked_bound_report_links_tracks_and_carries_no_external_ref(hive, monkeypatch):
    """External-intake D-c: a BOUND report is tracked by the filed epic (`bd dep add <report>
    <epic> -t tracks`, non-blocking), never made its child, and its external_ref is not copied."""
    fb = FakeBdAdopt()
    monkeypatch.setattr(bd_mod, "_run", fb)
    spec = hive.tmp / "tracked.yaml"
    spec.write_text(
        "\n".join(
            [
                "epic:",
                "  title: Deliver the login fix",
                "  description: from a held report",
                "  tracks: [rep-1]",
                "issues:",
                "  - handle: a",
                "    title: fix it",
                "    acceptance: fixed",
                "    component: runtime",
                "    deps: []",
            ]
        )
        + "\n"
    )

    plan.file(spec=str(spec), dry_run=False, save="", hive="myrepo")

    assert not fb.imported
    assert "--external-ref" not in fb.create_args(title="Deliver the login fix")
    assert _dep_add_args(fb) == ["dep", "add", "rep-1", "mr-1", "-t", "tracks"]
    assert not any(
        args[:2] == ["dep", "add"] and args[2] == "rep-1" and "parent-child" in args
        for _actor, args in fb.calls
    )


# ---- adopt verb: seed a frame from a promoted report ------------------------


class FakeBdAdoptShow(FakeBd):
    """Serves `bd show <bead> --json` for the adopt verb from a canned bead map; everything else
    flows through the base fake."""

    def __init__(self, beads):
        super().__init__()
        self._beads = {b["id"]: b for b in beads}

    def __call__(
        self, cmd, *, check=True, capture=False, env=None, cwd=None, text_input=None, timeout=None
    ):
        if cmd and cmd[0] == "bd":
            args = list(cmd[1:])
            while args and args[0] in ("-C", "--actor"):
                args = args[2:]
            if args and args[0] == "show":
                self.calls.append((None, args))
                bead = self._beads.get(args[1])
                return _CP(0, json.dumps([bead] if bead else []) + "\n", "")
        return super().__call__(
            cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input
        )


def test_adopt_seeds_frame_from_promoted_bead(hive, monkeypatch):
    """`ws plan adopt <promoted-bead>` writes a seed frame: origin id under `adopts`, report text
    seeding the epic, and native provenance carried through."""
    report = {
        "id": "rep-1",
        "title": "login broken",
        "description": "cannot log in",
        "labels": [state.INTAKE_PROMOTED, state.ORIGIN_GITHUB],
        "source_system": "github",
        "external_ref": "gh-9",
    }
    fb = FakeBdAdoptShow([report])
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    out = hive.tmp / "frame.yaml"
    result = _runner.invoke(app, ["plan", "adopt", "rep-1", "--out", str(out), "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    text = out.read_text()
    assert "rep-1" in text  # recorded under adopts
    assert "login broken" in text  # report text seeds the frame
    assert "source_system: github" in text
    assert "external_ref: gh-9" in text


def test_adopt_refuses_non_promoted_bead(hive, monkeypatch):
    """Only reports handed over by triage `promote` (intake:promoted) are adoptable — an untriaged
    bead is refused (exit non-zero) so adopt only consumes the promoted queue."""
    report = {"id": "rep-2", "title": "x", "labels": [state.INTAKE_UNTRIAGED]}
    fb = FakeBdAdoptShow([report])
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    result = _runner.invoke(app, ["plan", "adopt", "rep-2", "--hive", "myrepo"])
    assert result.exit_code != 0
    assert "not promoted" in result.output


# ---- check: standalone validation ------------------------------------------


def test_check_valid_spec_exits_zero(hive):
    """check exits 0 and prints '✓ valid' for a well-formed spec."""
    spec = _write_spec(hive)
    result = _runner.invoke(app, ["plan", "check", str(spec), "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "✓ valid" in result.output


def test_check_invalid_spec_exits_nonzero_and_prints_problems(hive):
    """check exits non-zero and prints each validation problem for a bad spec."""
    bad = hive.tmp / "bad.yaml"
    bad.write_text(
        "epic:\n  title: E\nissues:\n  - handle: a\n    title: t\n"
    )  # missing acceptance
    result = _runner.invoke(app, ["plan", "check", str(bad), "--hive", "myrepo"])
    assert result.exit_code != 0
    assert "acceptance" in result.output


def test_check_rejects_out_of_set_release_value(hive):
    """`release:` is a closed dimension (breaking|feature|fix) — an out-of-set value fails
    `bh plan check` (bh-k2j8.2)."""
    bad = hive.tmp / "bad_release.yaml"
    bad.write_text(
        "epic:\n  title: E\nissues:\n"
        "  - handle: a\n    title: t\n    acceptance: 'done'\n    release: major\n"
    )
    result = _runner.invoke(app, ["plan", "check", str(bad), "--hive", "myrepo"])
    assert result.exit_code != 0
    assert "release" in result.output
    assert "major" in result.output


def test_check_accepts_any_wave_value_alongside_batch(hive):
    """`wave:<name>` is an open batching label, accepted for any name, and coexists with
    `batch:` on the same issue without conflict (bh-k2j8.2)."""
    spec = hive.tmp / "wave.yaml"
    spec.write_text(
        "epic:\n  title: E\nissues:\n"
        "  - handle: a\n    title: t\n    acceptance: 'done'\n"
        "    release: feature\n    wave: launch-week\n    batch: same-file\n"
    )
    result = _runner.invoke(app, ["plan", "check", str(spec), "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "✓ valid" in result.output


def _json_payload(result) -> dict:
    """Parse a `--json` payload from CLI output, tolerating log noise around it (the `hive`
    fixture's deprecated WS_CONFIG env triggers structlog warning lines that CliRunner mixes
    into the stream, before or after the payload). The pretty-printed payload starts on a
    line that is exactly '{'; raw_decode stops at its closing brace, ignoring trailing noise."""
    lines = result.output.splitlines()
    payload, _end = json.JSONDecoder().raw_decode("\n".join(lines[lines.index("{") :]))
    return payload


def _stub_spec(hive) -> Path:
    """A spec that is structurally valid but carries one STUB: acceptance (issue 'a')."""
    spec = hive.tmp / "stub.yaml"
    spec.write_text(
        "epic:\n  title: E\nissues:\n"
        "  - handle: a\n    title: t\n    acceptance: 'STUB: planner to replace'\n"
        "  - handle: b\n    title: u\n    acceptance: works\n    deps: [a]\n"
    )
    return spec


def test_check_stubbed_spec_warns_but_exits_zero(hive):
    """A STUB: acceptance is a WARNING, not an error: check prints the debt but stays exit 0
    and still prints '✓ valid' — visible, never blocking, never silently convention-clean."""
    result = _runner.invoke(app, ["plan", "check", str(_stub_spec(hive)), "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "stubbed" in result.output
    assert "replace before review" in result.output
    assert "✓ valid" in result.output


def test_check_json_missing_acceptance_lists_ids(hive):
    """check --json exposes the machine shape the planner skill's drafting mode consumes:
    `missing_acceptance: [ids...]` plus structured {id, field, severity, message} records."""
    bad = hive.tmp / "bad.yaml"
    bad.write_text(
        "epic:\n  title: E\nissues:\n"
        "  - handle: a\n    title: t\n"  # missing acceptance
        "  - handle: b\n    title: u\n    acceptance: works\n"
    )
    result = _runner.invoke(app, ["plan", "check", str(bad), "--json", "--hive", "myrepo"])
    assert result.exit_code != 0  # the missing acceptance is still an ERROR
    payload = _json_payload(result)
    assert payload["valid"] is False
    assert payload["missing_acceptance"] == ["a"]
    assert payload["stubbed_acceptance"] == []
    record = payload["acceptance_problems"][0]
    assert record["id"] == "a"
    assert record["field"] == "acceptance"
    assert record["severity"] == "error"
    assert any("acceptance" in p for p in payload["problems"])


def test_check_json_stubbed_spec_is_valid_with_stub_ids(hive):
    """check --json on a stub-only spec: valid true (exit 0) with the stub listed as debt."""
    result = _runner.invoke(
        app, ["plan", "check", str(_stub_spec(hive)), "--json", "--hive", "myrepo"]
    )
    assert result.exit_code == 0, result.output
    payload = _json_payload(result)
    assert payload["valid"] is True
    assert payload["problems"] == []
    assert payload["missing_acceptance"] == []
    assert payload["stubbed_acceptance"] == ["a"]
    assert any("stubbed" in w for w in payload["warnings"])


# ---- approve: fixtures + fake bd ----------------------------------------


class FakeBdApprove(FakeBd):
    """Extends FakeBd for approve tests: configurable `bd state` + `bd gate list` responses."""

    def __init__(self, kickoff_state="pending", gates=None):
        super().__init__()
        self.kickoff_state = kickoff_state
        self._gates = gates or []

    def __call__(
        self, cmd, *, check=True, capture=False, env=None, cwd=None, text_input=None, timeout=None
    ):
        if not cmd or cmd[0] != "bd":
            return real_run(
                cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input
            )
        args = list(cmd[1:])
        actor = None
        while args and args[0] in ("-C", "--actor"):
            if args[0] == "--actor":
                actor = args[1]
            args = args[2:]
        self.calls.append((actor, list(args)))

        if args and args[0] == "state":
            # bd state <epic> kickoff → return configured state
            return _CP(0, self.kickoff_state + "\n", "")
        if args and len(args) > 1 and args[0] == "gate" and args[1] == "list":
            # bd gate list --json → return configured gates as JSON
            return _CP(0, json.dumps(self._gates) + "\n", "")
        return _CP(0, "", "")


@pytest.fixture
def fakebd_approve(monkeypatch):
    """Default: kickoff=pending + one open kickoff gate for epic-1."""
    gates = [{"id": "gate-42", "status": "open", "description": "kickoff epic-1"}]
    fb = FakeBdApprove(kickoff_state="pending", gates=gates)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    # approve now gates on the convention validator; neutralize it here so these tests exercise
    # gate-resolution mechanics. The gate's own tests (test_approve_*_conventions) drive it.
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])
    return fb


# ---- approve: success cases -------------------------------------------------


def test_approve_resolves_gate_and_sets_state(hive, fakebd_approve):
    """approve resolves the open kickoff gate and sets kickoff=approved on the epic."""
    plan.approve(epic="epic-1", hive="myrepo")

    # state was queried first
    assert fakebd_approve.did("state", "epic-1", "kickoff")
    # gate was resolved
    assert fakebd_approve.did("gate", "resolve", "gate-42")
    # kickoff=approved was set on the epic
    assert fakebd_approve.did("set-state", "epic-1", "kickoff=approved")


def test_approve_does_not_open_mol_branch(hive, fakebd_approve):
    """Plane separation: approve is pure planning — it must NOT create the container branch.
    The integration plane opens wt/bead/epic/<epic> on first start/assign (worktree.ensure,
    kind='epic')."""
    plan.approve(epic="epic-1", hive="myrepo")
    branches = _git("branch", "--list", "wt/bead/epic/epic-1", cwd=hive.main).stdout.strip()
    assert branches == "", "approve must not open the container branch"


def test_approve_resolves_multiple_gates(hive, monkeypatch):
    """When multiple kickoff gates exist (multi-root molecule), all open ones are resolved."""
    gates = [
        {"id": "gate-1", "status": "open", "description": "kickoff epic-x"},
        {"id": "gate-2", "status": "open", "description": "kickoff epic-x"},
        # closed gate for the same epic — must NOT be resolved
        {"id": "gate-3", "status": "closed", "description": "kickoff epic-x"},
    ]
    fb = FakeBdApprove(kickoff_state="pending", gates=gates)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])

    plan.approve(epic="epic-x", hive="myrepo")

    assert fb.did("gate", "resolve", "gate-1")
    assert fb.did("gate", "resolve", "gate-2")
    assert not fb.did("gate", "resolve", "gate-3")
    assert fb.did("set-state", "epic-x", "kickoff=approved")


def test_approve_skips_gates_for_other_epics(hive, monkeypatch):
    """Gates belonging to a different epic are not resolved."""
    gates = [
        {"id": "gate-mine", "status": "open", "description": "kickoff epic-target"},
        {"id": "gate-other", "status": "open", "description": "kickoff epic-other"},
    ]
    fb = FakeBdApprove(kickoff_state="pending", gates=gates)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])

    plan.approve(epic="epic-target", hive="myrepo")

    assert fb.did("gate", "resolve", "gate-mine")
    assert not fb.did("gate", "resolve", "gate-other")
    assert fb.did("set-state", "epic-target", "kickoff=approved")


# ---- approve: reconciling half-states (idempotent convergence) ---------------


def test_approve_noop_when_already_fully_approved(hive, monkeypatch, capsys):
    """kickoff=approved with no open gates is the reconciled fixpoint — approve is a clean
    no-op (exit 0, nothing resolved, nothing restamped)."""
    fb = FakeBdApprove(kickoff_state="approved", gates=[])
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])

    plan.approve(epic="epic-1", hive="myrepo")

    assert "already approved" in capsys.readouterr().out
    assert not fb.did("gate", "resolve")
    assert not fb.did("set-state", "epic-1", "kickoff=approved")


def test_approve_converges_approved_state_with_open_gates(hive, monkeypatch):
    """The bh-3a8r incident shape: kickoff=approved was stamped but the root kickoff gates are
    still open. Re-running approve resolves the leftover gates (no raw gate ids, no
    BH_BD_PASS_ENABLED) and leaves the already-approved state alone."""
    gates = [{"id": "gate-7", "status": "open", "description": "kickoff epic-1"}]
    fb = FakeBdApprove(kickoff_state="approved", gates=gates)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])

    plan.approve(epic="epic-1", hive="myrepo")

    assert fb.did("gate", "resolve", "gate-7")
    assert not fb.did("set-state", "epic-1", "kickoff=approved")


def test_approve_converges_pending_state_with_no_open_gates(hive, monkeypatch):
    """The mirror half-state: gates were hand-resolved but kickoff still says pending.
    approve flips the state to approved (nothing left to resolve) instead of aborting."""
    gates = [{"id": "gate-99", "status": "closed", "description": "kickoff epic-2"}]
    fb = FakeBdApprove(kickoff_state="pending", gates=gates)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])

    plan.approve(epic="epic-2", hive="myrepo")

    assert not fb.did("gate", "resolve")
    assert fb.did("set-state", "epic-2", "kickoff=approved")


def test_approve_rerun_after_converge_is_noop(hive, monkeypatch, capsys):
    """approve twice in a row: the first converges, the second is a clean no-op — re-running
    is always safe."""
    gates = [{"id": "gate-7", "status": "open", "description": "kickoff epic-1"}]
    fb = FakeBdApprove(kickoff_state="pending", gates=gates)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: [])

    plan.approve(epic="epic-1", hive="myrepo")
    assert fb.did("gate", "resolve", "gate-7")

    # reflect the converged world, then re-run
    fb.kickoff_state = "approved"
    fb._gates = []
    fb.calls.clear()
    plan.approve(epic="epic-1", hive="myrepo")
    assert "already approved" in capsys.readouterr().out
    assert not fb.did("gate", "resolve")
    assert not fb.did("set-state")


def test_approve_refuses_when_kickoff_unset(hive, monkeypatch, capsys):
    """An epic whose kickoff was never stamped is an UNFILED shape, not a half-state — approve
    refuses through the convention gate (which points at `plan repair`, the verb that stamps
    kickoff=pending) instead of converging it silently."""
    fb = FakeBdApprove(kickoff_state="", gates=[])
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(plan, "verify_epic", lambda *a, **k: ["kickoff state unset on epic-3"])

    with pytest.raises(typer.Exit):
        plan.approve(epic="epic-3", hive="myrepo")

    err = capsys.readouterr().err
    assert "plan repair" in err
    assert not fb.did("set-state", "epic-3", "kickoff=approved")


# ---- approve: convention gate -----------------------------------------------
#
# approve now refuses to finalize a MALFORMED molecule, surfacing plan.verify_epic's problem list.
# These reuse FakeBdVerify (defined with the verify tests below), which serves a well-formed
# molecule and lets each convention be flipped; late name binding makes the forward reference fine.


def test_approve_refuses_malformed_molecule_conventions(hive, monkeypatch, capsys):
    """A molecule with an open kickoff gate but a broken convention (no swarm) is NOT approved —
    approve prints the validator's specific problem and exits non-zero."""
    fb = FakeBdVerify(kickoff="pending", swarm_epics=())
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    with pytest.raises(typer.Exit):
        plan.approve(epic="epic-1", hive="myrepo")
    assert "no bd swarm" in capsys.readouterr().err
    assert not fb.did("set-state", "epic-1", "kickoff=approved")


def test_approve_passes_wellformed_molecule(hive, monkeypatch):
    """A well-formed molecule passes the gate and is approved (gate resolved, kickoff=approved)."""
    fb = FakeBdVerify(kickoff="pending")
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    plan.approve(epic="epic-1", hive="myrepo")
    assert fb.did("gate", "resolve", "g-0")
    assert fb.did("set-state", "epic-1", "kickoff=approved")


def test_approve_bhdebug_overrides_malformed_molecule(hive, monkeypatch, capsys):
    """BH_DEBUG downgrades the convention gate to a warning so a human can force approve through."""
    fb = FakeBdVerify(kickoff="pending", swarm_epics=())
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setenv("BH_DEBUG", "1")
    plan.approve(epic="epic-1", hive="myrepo")
    assert "BH_DEBUG override" in capsys.readouterr().err
    assert fb.did("set-state", "epic-1", "kickoff=approved")


# ---- show: FakeBd for bd show + bd list --parent ----------------------------


_FILED_CHILDREN = [
    {
        "id": "epic-1.1",
        "title": "scaffold",
        "issue_type": "feature",
        "status": "open",
        "labels": ["component:runtime", "model:anthropic/sonnet"],
        "acceptance_criteria": "module exists",
        "dependencies": [
            {
                "issue_id": "epic-1.1",
                "depends_on_id": "epic-1",
                "type": "parent-child",
                "created_at": "",
                "created_by": "",
                "metadata": "{}",
            },
        ],
    },
    {
        "id": "epic-1.2",
        "title": "wire it",
        "issue_type": "task",
        "status": "open",
        "labels": ["model:anthropic/opus"],
        "acceptance_criteria": "wired up",
        "dependencies": [
            {
                "issue_id": "epic-1.2",
                "depends_on_id": "epic-1",
                "type": "parent-child",
                "created_at": "",
                "created_by": "",
                "metadata": "{}",
            },
            {
                "issue_id": "epic-1.2",
                "depends_on_id": "epic-1.1",
                "type": "blocks",
                "created_at": "",
                "created_by": "",
                "metadata": "{}",
            },
        ],
    },
]


class FakeBdShow(FakeBd):
    """Extends FakeBd for show tests: serves `bd show <epic>` + `bd list --parent <epic>`."""

    def __init__(self, epic_id: str, epic_title: str, children: list):
        super().__init__()
        self._epic_id = epic_id
        self._epic_title = epic_title
        self._children = children

    def __call__(
        self, cmd, *, check=True, capture=False, env=None, cwd=None, text_input=None, timeout=None
    ):
        if not cmd or cmd[0] != "bd":
            return real_run(
                cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input
            )
        args = list(cmd[1:])
        actor = None
        while args and args[0] in ("-C", "--actor"):
            if args[0] == "--actor":
                actor = args[1]
            args = args[2:]
        self.calls.append((actor, list(args)))

        if args and args[0] == "show" and self._epic_id in args:
            epic = {
                "id": self._epic_id,
                "title": self._epic_title,
                "issue_type": "epic",
                "description": "",
            }
            return _CP(0, json.dumps([epic]) + "\n", "")
        if args and args[0] == "list" and "--parent" in args:
            return _CP(0, json.dumps(self._children) + "\n", "")
        return _CP(0, "", "")


# ---- show: from spec --------------------------------------------------------


def test_show_from_spec_renders_epic_issues_and_roots(hive):
    """ws plan show <spec> renders the epic title, issues in topo order, and root set."""
    spec = _write_spec(hive)
    result = _runner.invoke(app, ["plan", "show", str(spec), "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    # Header identifies source as spec
    assert "from spec" in result.output
    # Epic title present
    assert "Add widgets" in result.output
    # Both issues rendered
    assert "scaffold" in result.output
    assert "wire it" in result.output
    # Topo order: a (no deps) before b (depends on a)
    assert result.output.index("scaffold") < result.output.index("wire it")
    # Root set rendered
    assert "roots" in result.output


def test_show_from_spec_shows_labels_and_deps(hive):
    """ws plan show shows dimension labels and dep handles for each issue."""
    spec = _write_spec(hive)
    result = _runner.invoke(app, ["plan", "show", str(spec), "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    # Issue 'a' carries component:runtime label from spec
    assert "component:runtime" in result.output
    # Issue 'b' has a dep listed
    assert "deps" in result.output


# ---- show: from epic (filed) ------------------------------------------------


def test_show_from_epic_renders_filed_molecule(hive, monkeypatch):
    """ws plan show <epic_id> renders the filed molecule from beads (round-trip view)."""
    fb = FakeBdShow("epic-1", "Add widgets", _FILED_CHILDREN)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)

    result = _runner.invoke(app, ["plan", "show", "epic-1", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    # Header identifies source as beads
    assert "from beads (filed)" in result.output
    # Epic title present
    assert "Add widgets" in result.output
    # Both issues rendered
    assert "scaffold" in result.output
    assert "wire it" in result.output
    # Topo order: epic-1.1 (root) before epic-1.2 (depends on epic-1.1)
    assert result.output.index("scaffold") < result.output.index("wire it")
    # Dimension labels visible (triplet labels suppressed)
    assert "model:anthropic/sonnet" in result.output
    # wire it's dep on scaffold is shown
    assert "epic-1.1" in result.output
    # Root set rendered
    assert "roots" in result.output


# ---- show: originating (adopted) reports ------------------------------------

_ORIGIN_CHILD = {
    "id": "rep-9",
    "title": "user report",
    "issue_type": "bug",
    "status": "open",
    "labels": ["intake:promoted", "origin:github"],
    "source_system": "github",
    "external_ref": "gh-9",
    "acceptance_criteria": "",  # a report has no acceptance — must NOT be treated as work
    "dependencies": [{"depends_on_id": "epic-1", "type": "parent-child"}],
}


def test_show_from_epic_displays_originating_reports(hive, monkeypatch):
    """Round-trip: `ws plan show <epic>` surfaces the adopted originating report(s) in their own
    section (with channel + provenance), while the work siblings still render normally."""
    fb = FakeBdShow("epic-1", "Add widgets", _FILED_CHILDREN + [_ORIGIN_CHILD])
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    result = _runner.invoke(app, ["plan", "show", "epic-1", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "originating reports" in result.output
    assert "rep-9" in result.output
    assert "gh-9" in result.output  # native provenance shown for traceability
    # the report is a source link, NOT a work sibling — the real work cards still render
    assert "scaffold" in result.output and "wire it" in result.output


def test_show_from_epic_omits_originating_section_when_not_adopted(hive, monkeypatch):
    """A non-adopted molecule shows no 'originating reports' section (the feature is inert)."""
    fb = FakeBdShow("epic-1", "Add widgets", _FILED_CHILDREN)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    result = _runner.invoke(app, ["plan", "show", "epic-1", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "originating reports" not in result.output


# ---- status: FakeBd + fixtures -----------------------------------------------

_SWARMS_LIST = {
    "schema_version": 1,
    "swarms": [
        {
            "id": "sw-1",
            "epic_id": "epic-1",
            "epic_title": "Feature Alpha",
            "completed_issues": 2,
            "total_issues": 5,
            "progress_percent": 40,
            "status": "open",
        },
        {
            "id": "sw-2",
            "epic_id": "epic-2",
            "epic_title": "Feature Beta",
            "completed_issues": 0,
            "total_issues": 3,
            "progress_percent": 0,
            "status": "open",
        },
    ],
}

_SWARM_STATUS_EPIC1 = {
    "epic_id": "epic-1",
    "epic_title": "Feature Alpha",
    "total_issues": 5,
    "progress_percent": 40,
    "completed": [{"id": "epic-1.1"}, {"id": "epic-1.2"}],
    "active": [{"id": "epic-1.3"}],
    "ready": [{"id": "epic-1.4"}],
    "blocked": [{"id": "epic-1.5"}],
    "active_count": 1,
    "ready_count": 1,
    "blocked_count": 1,
}


class FakeBdStatus(FakeBd):
    """Extends FakeBd for status tests: serves swarm list, swarm status, and state queries."""

    def __init__(self, swarms_list=None, swarm_status_by_epic=None, kickoff_by_epic=None):
        super().__init__()
        self._swarms_list = swarms_list or {"schema_version": 1, "swarms": []}
        self._swarm_status_by_epic = swarm_status_by_epic or {}
        self._kickoff_by_epic = kickoff_by_epic or {}

    def __call__(
        self, cmd, *, check=True, capture=False, env=None, cwd=None, text_input=None, timeout=None
    ):
        if not cmd or cmd[0] != "bd":
            return real_run(
                cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input
            )
        args = list(cmd[1:])
        actor = None
        while args and args[0] in ("-C", "--actor"):
            if args[0] == "--actor":
                actor = args[1]
            args = args[2:]
        self.calls.append((actor, list(args)))

        # bd swarm list [--json]
        if len(args) >= 2 and args[0] == "swarm" and args[1] == "list":
            return _CP(0, json.dumps(self._swarms_list) + "\n", "")
        # bd swarm status <epic> [--json]
        if len(args) >= 3 and args[0] == "swarm" and args[1] == "status":
            epic_id = args[2]
            data = self._swarm_status_by_epic.get(epic_id, {})
            return _CP(0, json.dumps(data) + "\n", "")
        # bd list --id <csv> --brief [--json] (states_for)
        if args[:1] == ["list"] and "--id" in args:
            epic_ids = args[args.index("--id") + 1].split(",")
            rows = [
                {
                    "id": epic_id,
                    "labels": (
                        [f"kickoff:{self._kickoff_by_epic[epic_id]}"]
                        if self._kickoff_by_epic.get(epic_id)
                        else []
                    ),
                }
                for epic_id in epic_ids
                if epic_id in self._kickoff_by_epic
            ]
            return _CP(0, json.dumps(rows) + "\n", "")
        # bd state <epic> kickoff  (plain text, no --json flag)
        if len(args) >= 2 and args[0] == "state":
            epic_id = args[1]
            kickoff = self._kickoff_by_epic.get(epic_id, "")
            return _CP(0, kickoff + "\n", "")
        return _CP(0, "", "")


@pytest.fixture
def fakebd_status(monkeypatch):
    """Two swarms: epic-1 (kickoff=pending) and epic-2 (kickoff=approved)."""
    fb = FakeBdStatus(
        swarms_list=_SWARMS_LIST,
        swarm_status_by_epic={"epic-1": _SWARM_STATUS_EPIC1},
        kickoff_by_epic={"epic-1": "pending", "epic-2": "approved"},
    )
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    return fb


# ---- status: list (no epic arg) -----------------------------------------------


def test_status_list_shows_each_epic_with_kickoff(hive, fakebd_status):
    """ws plan status (no arg) lists all swarms, each with its kickoff column."""
    result = _runner.invoke(app, ["plan", "status", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "epic-1" in result.output
    assert "epic-2" in result.output
    assert "Feature Alpha" in result.output
    assert "Feature Beta" in result.output
    assert "pending" in result.output
    assert "approved" in result.output


def test_status_list_shows_progress(hive, fakebd_status):
    """ws plan status (no arg) shows completed/total progress for each swarm."""
    result = _runner.invoke(app, ["plan", "status", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "2/5" in result.output


def test_status_list_unset_kickoff_shows_dash(hive, monkeypatch):
    """ws plan status shows — for epics whose kickoff state is unset."""
    fb = FakeBdStatus(
        swarms_list=_SWARMS_LIST,
        kickoff_by_epic={"epic-1": "", "epic-2": ""},
    )
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    result = _runner.invoke(app, ["plan", "status", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "—" in result.output


def test_status_list_uses_fixed_bd_calls_and_preserves_legacy_rendering(hive, monkeypatch):
    """Swarm count does not change call count; batching changes no output bytes."""
    swarms = [
        {
            "epic_id": f"epic-{idx}",
            "epic_title": f"Feature {idx}",
            "completed_issues": idx % 4,
            "total_issues": 5,
        }
        for idx in range(80)
    ]
    kickoff = {f"epic-{idx}": ("approved" if idx % 2 else "pending") for idx in range(80)}
    fb = FakeBdStatus(swarms_list={"swarms": swarms}, kickoff_by_epic=kickoff)
    monkeypatch.setattr(bd_mod, "_run", fb)

    result = _runner.invoke(app, ["plan", "status", "--hive", "myrepo"])

    expected = "".join(
        f"  {sw['epic_id']}  {sw['epic_title']}  "
        f"{sw['completed_issues']}/{sw['total_issues']}  "
        f"kickoff={kickoff[sw['epic_id']]}\n"
        for sw in swarms
    )
    assert result.exit_code == 0, result.output
    rendered = "".join(
        f"{line}\n" for line in result.output.splitlines() if line.startswith("  epic-")
    )
    assert rendered == expected
    calls = [args for _actor, args in fb.calls]
    assert len(calls) == 3  # the fake leaves the query unanswered; test_swarm_list.py answers it
    assert sum(args[:1] == ["sql"] for args in calls) == 1
    assert sum(args[:2] == ["swarm", "list"] for args in calls) == 1
    assert sum(args[:1] == ["list"] and "--id" in args for args in calls) == 1
    assert not any(args[:1] == ["state"] for args in calls)


# ---- status: with epic arg ----------------------------------------------------


def test_status_epic_shows_detail_and_kickoff(hive, fakebd_status):
    """ws plan status <epic> shows swarm detail and kickoff state."""
    result = _runner.invoke(app, ["plan", "status", "epic-1", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "epic-1" in result.output
    assert "Feature Alpha" in result.output
    assert "kickoff" in result.output
    assert "pending" in result.output


def test_status_epic_shows_active_ready_blocked(hive, fakebd_status):
    """ws plan status <epic> shows active, ready, and blocked issue groups."""
    result = _runner.invoke(app, ["plan", "status", "epic-1", "--hive", "myrepo"])
    assert result.exit_code == 0, result.output
    assert "active" in result.output
    assert "ready" in result.output
    assert "blocked" in result.output


# ---- verify: filed-molecule convention gate ---------------------------------
#
# A well-formed filed molecule: epic-1 (issue_type=epic) with two children carrying the
# identity triplet + valid closed-dim labels, a swarm over the epic, a kickoff gate blocking
# the root, and kickoff=approved. Each malformed variant flips exactly one of those.

_TRIPLET = ["provider:github", "org:myorg", "repo:myrepo"]


def _child(
    cid,
    title,
    *,
    labels,
    deps=(),
    acceptance="works",
    issue_type="feature",
    status="open",
    complexity="MEDIUM",
):
    """A filed-child dict shaped like `bd list --parent --all` output (sibling deps as 'blocks').
    `status="closed"` models a predecessor that has since merged out of the active molecule."""
    dependencies = [{"depends_on_id": "epic-1", "type": "parent-child"}]
    dependencies += [{"depends_on_id": d, "type": "blocks"} for d in deps]
    labels = list(labels)
    if complexity is not None and not any(label.startswith("complexity:") for label in labels):
        labels.append(f"complexity:{complexity}")
    return {
        "id": cid,
        "title": title,
        "issue_type": issue_type,
        "status": status,
        "labels": labels,
        "acceptance_criteria": acceptance,
        "dependencies": dependencies,
    }


def _good_children():
    return [
        _child("epic-1.1", "scaffold", labels=_TRIPLET + ["model:anthropic/sonnet"]),
        _child(
            "epic-1.2",
            "wire it",
            labels=_TRIPLET + ["model:anthropic/sonnet"],
            deps=["epic-1.1"],
        ),
    ]


class FakeBdVerify(FakeBd):
    """Serves the read-only queries verify makes: `bd show <epic>`, `bd list --parent <epic>`,
    `bd dep list`, `bd gate list`, and `bd state <epic> kickoff`. Every field is configurable
    so each test can flip exactly one convention."""

    def __init__(
        self,
        *,
        epic_type="epic",
        epic_id="epic-1",
        children=None,
        swarm_epics=("epic-1",),
        gate_descs=("Ad-hoc gate blocking epic-1.1\n\nReason: kickoff epic-1",),
        kickoff="approved",
        epic_labels=("complexity:MEDIUM",),
    ):
        super().__init__()
        self._epic_type = epic_type
        self._epic_id = epic_id
        self._children = _good_children() if children is None else children
        self._swarm_epics = list(swarm_epics)
        self._gate_descs = list(gate_descs)
        self._kickoff = kickoff
        self._epic_labels = list(epic_labels)

    def __call__(
        self, cmd, *, check=True, capture=False, env=None, cwd=None, text_input=None, timeout=None
    ):
        if not cmd or cmd[0] != "bd":
            return real_run(
                cmd, check=check, capture=capture, env=env, cwd=cwd, text_input=text_input
            )
        args = list(cmd[1:])
        while args and args[0] in ("-C", "--actor"):
            args = args[2:]
        self.calls.append((None, list(args)))

        if args and args[0] == "show":
            epic = {
                "id": self._epic_id,
                "title": "Add widgets",
                "issue_type": self._epic_type,
                "description": "why",
                "labels": self._epic_labels,
            }
            return _CP(0, json.dumps([epic]) + "\n", "")
        if args[:1] == ["list"] and "--id" in args:
            epic_ids = args[args.index("--id") + 1].split(",")
            labels = [f"kickoff:{self._kickoff}"] if self._kickoff else []
            return _CP(
                0,
                json.dumps([{"id": epic_id, "labels": labels} for epic_id in epic_ids]) + "\n",
                "",
            )
        if args and args[0] == "list" and "--parent" in args:
            return _CP(0, json.dumps(self._children) + "\n", "")
        if len(args) >= 3 and args[0] == "dep" and args[1] == "list":
            related = (
                [{"id": "sw-1", "issue_type": "molecule", "mol_type": "swarm"}]
                if args[2] in self._swarm_epics
                else []
            )
            return _CP(0, json.dumps(related) + "\n", "")
        if len(args) >= 2 and args[0] == "gate" and args[1] == "list":
            gates = [
                {"id": f"g-{i}", "status": "open", "description": d}
                for i, d in enumerate(self._gate_descs)
            ]
            return _CP(0, json.dumps(gates) + "\n", "")
        if args and args[0] == "state":
            return _CP(0, self._kickoff + "\n", "")
        return _CP(0, "", "")


def _verify(hive, monkeypatch, **kwargs):
    fb = FakeBdVerify(**kwargs)
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    return _runner.invoke(app, ["plan", "verify", "epic-1", "--hive", "myrepo"])


def test_verify_wellformed_molecule_exits_zero(hive, monkeypatch):
    """A well-formed filed molecule prints an OK line and exits 0."""
    result = _verify(hive, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "✓ verified" in result.output


def test_verify_batches_kickoff_states_for_root_and_nested_coordinators(hive, monkeypatch):
    """The batch-shaped verify read stays one exact-id query, never one state process per epic."""
    children = _good_children() + [
        _child(
            "epic-1.3",
            "nested coordinator",
            labels=_TRIPLET,
            issue_type="epic",
            acceptance="",
        )
    ]
    fb = FakeBdVerify(children=children, swarm_epics=("epic-1", "epic-1.3"))
    monkeypatch.setattr(bd_mod, "_run", fb)

    _runner.invoke(app, ["plan", "verify", "epic-1", "--hive", "myrepo"])

    calls = [args for _actor, args in fb.calls]
    state_lists = [args for args in calls if args[:1] == ["list"] and "--id" in args]
    assert len(state_lists) == 1
    assert state_lists[0][state_lists[0].index("--id") + 1] == "epic-1,epic-1.3"
    assert not any(args[:1] == ["state"] for args in calls)


def test_verify_ignores_adopted_origin_report_child(hive, monkeypatch):
    """An adopted origin report is a child of the epic but NOT molecule work: it carries no
    acceptance and no identity triplet, yet verify must PASS — the report is held out of the
    work-sibling set, so it never triggers a spurious 'missing acceptance / label' problem."""
    children = _good_children() + [
        {
            "id": "rep-9",
            "title": "user report",
            "issue_type": "bug",
            "status": "open",
            "labels": ["intake:promoted", "origin:github"],  # no triplet, no closed dims
            "acceptance_criteria": "",  # no acceptance
            "dependencies": [{"depends_on_id": "epic-1", "type": "parent-child"}],
        }
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code == 0, result.output
    assert "rep-9" not in result.output  # the report is never flagged as a work sibling


def test_verify_all_origin_children_names_real_cause(hive, monkeypatch):
    """Every child filtered out as an origin report → the generic 'no issues' message is
    actively misleading (the epic HAS children); verify must name the real cause — the filtered
    count and the remediation (bh-l9s8.1)."""
    children = [
        {
            "id": f"rep-{i}",
            "title": f"user report {i}",
            "issue_type": "bug",
            "status": "open",
            "labels": ["intake:untriaged", "origin:report"],
            "acceptance_criteria": "",
            "dependencies": [{"depends_on_id": "epic-1", "type": "parent-child"}],
        }
        for i in (1, 2)
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code != 0
    assert "all 2 children are reports" in result.output
    assert "work accept <id>" in result.output
    assert "no issues: a molecule needs at least one issue" not in result.output
    # bh-l1m3p: an untriaged report under the epic is ambiguous, flagged before kickoff
    assert "rep-1: ambiguous child" in result.output
    assert "rep-2: ambiguous child" in result.output


def test_verify_flags_work_child_with_kickoff_label(hive, monkeypatch):
    """A work child carrying kickoff: state (epic state, not child state) fails verify with a
    message naming the child and the label (bh-l9s8.2)."""
    children = _good_children()
    children[0]["labels"] = children[0]["labels"] + ["kickoff:approved"]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code != 0
    assert "must not carry state labels" in result.output
    assert "kickoff:approved" in result.output
    assert children[0]["id"] in result.output


def test_verify_flags_nested_epic_child_with_intake_label(hive, monkeypatch):
    """A nested epic child stays in the sibling set whatever its labels; carrying a report's
    intake: state it fails verify with a message naming the child and the label (bh-l9s8.2)."""
    children = _good_children() + [
        _child(
            "epic-1.3",
            "nested coordinator",
            labels=_TRIPLET + ["intake:untriaged"],
            issue_type="epic",
            acceptance="",
        )
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code != 0
    assert "must not carry state labels" in result.output
    assert "intake:untriaged" in result.output


# ---- bh-l1m3p: origin: is provenance; binding + intake: disposition carry the role -------------


def test_verify_counts_accepted_in_place_report_child_as_work(hive, monkeypatch):
    """An intake report accepted in place (`intake:accepted`, `origin:report` kept) and parented
    under the epic IS molecule work: verify passes with it (its provenance labels are not state
    labels on work) and it is a sibling, so its missing acceptance is a problem (bh-c5nhv)."""
    accepted = _TRIPLET + ["model:anthropic/sonnet", "intake:accepted", "origin:report"]
    children = _good_children()
    children[1]["labels"] = children[1]["labels"] + ["intake:accepted", "origin:report"]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code == 0, result.output

    children = _good_children() + [
        _child("epic-1.3", "accepted report", labels=accepted, deps=["epic-1.1"], acceptance="")
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code != 0
    assert "epic-1.3" in result.output


def test_verify_counts_backfill_origin_child_as_work(hive, monkeypatch):
    """`origin:backfill` (backfill D1) is provenance: the child is work and verify passes."""
    children = _good_children()
    children[1]["labels"] = children[1]["labels"] + ["origin:backfill", "source:planning"]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code == 0, result.output
    assert "state labels" not in result.output


def test_verify_still_excludes_tracking_report_child(hive, monkeypatch):
    """A bound report that tracks separate work (`accept --work`: intake:accepted + the
    intake.source binding) stays a report even when hung child-of the epic: no acceptance, no
    triplet, no kickoff gate demanded, and it is not flagged as ambiguous."""
    tracking = _child(
        "rep-7", "tracked report", labels=["intake:accepted", "origin:github"], acceptance=""
    )
    tracking["metadata"] = {"intake.source": "{}"}
    result = _verify(hive, monkeypatch, children=_good_children() + [tracking])
    assert result.exit_code == 0, result.output
    assert "rep-7" not in result.output


def test_verify_flags_untriaged_report_child_as_ambiguous_before_kickoff(hive, monkeypatch):
    """An untriaged report hung under an epic is neither adopted provenance nor work: verify (the
    pre-kickoff gate) names it with the one-verb remedy, while it stays out of the work set."""
    report = _child(
        "rep-3", "never triaged", labels=["intake:untriaged", "origin:report"], acceptance=""
    )
    result = _verify(hive, monkeypatch, children=_good_children() + [report])
    assert result.exit_code != 0
    assert "rep-3: ambiguous child" in result.output
    assert "work promote rep-3" in result.output
    assert "work accept rep-3" in result.output
    assert "no kickoff gate" not in result.output  # not a work root


def test_verify_genuinely_childless_epic_keeps_plain_message(hive, monkeypatch):
    """With NO children at all the existing 'no issues' message stands — the origin-report
    rewrite only fires when filtered children explain the emptiness (bh-l9s8.1)."""
    result = _verify(hive, monkeypatch, children=[])
    assert result.exit_code != 0
    assert "no issues: a molecule needs at least one issue" in result.output


def test_verify_is_read_only(hive, monkeypatch):
    """verify makes no mutating bd calls (create/update/set-state/gate resolve/swarm create)."""
    fb = FakeBdVerify()
    monkeypatch.setattr(bd_mod, "_run", fb)
    monkeypatch.setattr(bd_mod, "_run", fb)
    _runner.invoke(app, ["plan", "verify", "epic-1", "--hive", "myrepo"])
    mutating = {"create", "update", "set-state", "delete", "close", "resolve"}
    for _actor, args in fb.calls:
        assert not (set(args) & mutating), f"verify must not mutate — saw {args}"


def test_verify_missing_swarm_exits_nonzero(hive, monkeypatch):
    """No swarm over the epic → a specific 'no bd swarm' problem, non-zero exit."""
    result = _verify(hive, monkeypatch, swarm_epics=())
    assert result.exit_code != 0
    assert "no bd swarm" in result.output


def test_verify_uses_narrow_stored_swarm_relation(hive, monkeypatch):
    """Existence reads one epic's related beads, never the computed all-swarms dashboard."""
    fb = FakeBdVerify()
    monkeypatch.setattr(bd_mod, "_run", fb)
    result = _runner.invoke(app, ["plan", "verify", "epic-1", "--hive", "myrepo"])

    assert result.exit_code == 0, result.output
    calls = [args for _actor, args in fb.calls]
    assert any(
        args[:3] == ["dep", "list", "epic-1"]
        and "--direction" in args
        and "up" in args
        and "--type" in args
        and "relates-to" in args
        for args in calls
    )
    assert not any(args[:2] == ["swarm", "list"] for args in calls)


def test_verify_missing_kickoff_gate_exits_nonzero(hive, monkeypatch):
    """No kickoff gate blocking the root → a specific 'no kickoff gate' problem, non-zero exit."""
    result = _verify(hive, monkeypatch, gate_descs=())
    assert result.exit_code != 0
    assert "no kickoff gate" in result.output
    assert "epic-1.1" in result.output  # names the specific root


def test_verify_unset_kickoff_state_exits_nonzero(hive, monkeypatch):
    """kickoff state unset → a specific 'kickoff state unset' problem, non-zero exit."""
    result = _verify(hive, monkeypatch, kickoff="")
    assert result.exit_code != 0
    assert "kickoff state unset" in result.output


def test_verify_missing_identity_labels_exits_nonzero(hive, monkeypatch):
    """A child missing the identity triplet → a specific 'missing identity label' problem."""
    children = [
        _child("epic-1.1", "scaffold", labels=["model:anthropic/sonnet"]),  # no provider/org/repo
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code != 0
    assert "missing identity label" in result.output
    assert "epic-1.1" in result.output


def test_verify_model_preference_is_not_a_closed_alias(hive, monkeypatch):
    """Provider/model preferences stay open even when dimensions.model lists suggestions."""
    children = [
        _child("epic-1.1", "scaffold", labels=_TRIPLET + ["model:provider/new-model"]),
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    "model",
    [
        "sonnet",
        "/model",
        "provider/",
        "provider/model/extra",
        "provider//model",
        "provider/model name",
        "provider/model,other",
    ],
)
def test_verify_rejects_malformed_model_preference(hive, monkeypatch, model):
    children = [_child("epic-1.1", "scaffold", labels=_TRIPLET + [f"model:{model}"])]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code != 0
    assert "model preference must match '<provider>/<model-name>'" in result.output


def test_verify_rejects_duplicate_model_preferences(hive, monkeypatch):
    children = [
        _child(
            "epic-1.1",
            "scaffold",
            labels=_TRIPLET + ["model:openai/gpt-9", "model:future/model-v2"],
        )
    ]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code != 0
    assert "expected at most one model preference, found 2" in result.output


def test_verify_missing_complexity_label_exits_nonzero(hive, monkeypatch):
    children = [_child("epic-1.1", "scaffold", labels=_TRIPLET, complexity=None)]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code != 0
    assert "expected exactly one complexity label, found 0" in result.output


def test_verify_applies_complexity_contract_to_nested_epic(hive, monkeypatch):
    children = [
        _child(
            "epic-1.1",
            "nested workstream",
            labels=_TRIPLET,
            issue_type="epic",
            complexity=None,
        )
    ]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code != 0
    assert "epic-1.1: expected exactly one complexity label, found 0" in result.output


def test_verify_treats_nested_epic_as_a_coordinator_not_leaf_work(hive, monkeypatch):
    """A workstream child owns its own kickoff plumbing and has no leaf acceptance itself."""
    coordinator = _child(
        "epic-1.1",
        "nested workstream",
        labels=_TRIPLET + ["kickoff:approved"],
        issue_type="epic",
        acceptance="",
    )
    nested_leaf = _child("epic-1.1.1", "nested leaf", labels=_TRIPLET, acceptance="nested works")
    parent_data = {
        "id": "epic-1",
        "title": "parent",
        "issue_type": "epic",
        "labels": ["complexity:MEDIUM"],
    }
    nested_data = {
        "id": "epic-1.1",
        "title": "nested",
        "issue_type": "epic",
        "labels": ["complexity:MEDIUM", *coordinator["labels"]],
    }
    monkeypatch.setattr(
        plan,
        "_epic_molecule",
        lambda eid, _cwd: (
            (
                parent_data,
                [
                    {
                        **coordinator,
                        "type": "epic",
                        "handle": "epic-1.1",
                        "deps": [],
                        "satisfied_deps": [],
                    }
                ],
                [],
            )
            if eid == "epic-1"
            else (
                nested_data,
                [
                    {
                        **nested_leaf,
                        "type": "feature",
                        "handle": "epic-1.1.1",
                        "deps": [],
                        "satisfied_deps": [],
                    }
                ],
                [],
            )
        ),
    )
    monkeypatch.setattr(plan, "_check_swarm", lambda *_args: [])
    monkeypatch.setattr(plan, "_check_kickoff_state", lambda *_args: [])
    gate_checks = []

    def _check_gates(eid, *_args):
        gate_checks.append(eid)
        return []

    monkeypatch.setattr(plan, "_check_kickoff_gates", _check_gates)

    assert plan.verify_epic("epic-1", plan.config.load(), hive.main) == []
    assert gate_checks == ["epic-1", "epic-1.1"]


def test_verify_reports_missing_nested_epic_container_plumbing(hive, monkeypatch):
    coordinator = {
        "handle": "epic-1.1",
        "title": "nested",
        "type": "epic",
        "labels": _TRIPLET + ["complexity:MEDIUM", "kickoff:pending"],
        "deps": [],
        "satisfied_deps": [],
        "acceptance": "",
    }
    parent_data = {
        "id": "epic-1",
        "title": "parent",
        "issue_type": "epic",
        "labels": ["complexity:MEDIUM"],
    }
    nested_data = {
        "id": "epic-1.1",
        "title": "nested",
        "issue_type": "epic",
        "labels": ["complexity:MEDIUM"],
    }
    monkeypatch.setattr(
        plan,
        "_epic_molecule",
        lambda eid, _cwd: (
            (parent_data, [coordinator], []) if eid == "epic-1" else (nested_data, [], [])
        ),
    )
    monkeypatch.setattr(
        plan,
        "_check_swarm",
        lambda eid, _cwd: [f"no bd swarm for {eid}"] if eid == "epic-1.1" else [],
    )
    monkeypatch.setattr(
        plan,
        "_check_kickoff_state",
        lambda eid, _cwd: [f"kickoff state unset on {eid}"] if eid == "epic-1.1" else [],
    )
    monkeypatch.setattr(
        plan,
        "_check_kickoff_gates",
        lambda eid, _issues, _cwd: [f"root {eid}.1: no kickoff gate"] if eid == "epic-1.1" else [],
    )

    problems = plan.verify_epic("epic-1", plan.config.load(), hive.main)

    assert "no bd swarm for epic-1.1" in problems
    assert "kickoff state unset on epic-1.1" in problems
    assert "root epic-1.1.1: no kickoff gate" in problems


def test_verify_duplicate_complexity_labels_exit_nonzero(hive, monkeypatch):
    children = [
        _child(
            "epic-1.1",
            "scaffold",
            labels=_TRIPLET + ["complexity:SIMPLE", "complexity:COMPLEX"],
        )
    ]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code != 0
    assert "expected exactly one complexity label, found 2" in result.output


def test_verify_noncanonical_complexity_label_exits_nonzero(hive, monkeypatch):
    children = [_child("epic-1.1", "scaffold", labels=_TRIPLET + ["complexity:complex"])]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code != 0
    assert "complexity 'complex' not in closed set" in result.output


def test_verify_allows_batch_model_preferences_for_late_bound_policy(hive, monkeypatch):
    children = [
        _child(
            "epic-1.1",
            "scaffold",
            labels=_TRIPLET + ["batch:g", "component:runtime", "model:provider/model-a"],
        ),
        _child(
            "epic-1.2",
            "wire it",
            labels=_TRIPLET + ["batch:g", "component:runtime", "model:provider/model-b"],
            deps=["epic-1.1"],
        ),
    ]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code == 0
    assert "mixed model preferences" not in result.output


def test_verify_non_epic_bead_exits_nonzero(hive, monkeypatch):
    """The verified bead not being an epic → a specific 'not an epic' problem."""
    result = _verify(hive, monkeypatch, epic_type="feature")
    assert result.exit_code != 0
    assert "not an epic" in result.output


def test_verify_structural_problem_from_validate_spec(hive, monkeypatch):
    """molecule.validate_spec still runs: a child missing acceptance surfaces its problem."""
    children = [
        _child("epic-1.1", "scaffold", labels=_TRIPLET, acceptance=""),  # missing acceptance
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code != 0
    assert "acceptance" in result.output


def test_verify_lists_each_problem_for_fully_malformed(hive, monkeypatch):
    """A hand-created molecule that flouts several conventions lists EACH problem at once."""
    children = [_child("epic-1.1", "scaffold", labels=["complexity:bogus"])]
    result = _verify(
        hive,
        monkeypatch,
        epic_type="task",
        children=children,
        swarm_epics=(),
        gate_descs=(),
        kickoff="",
    )
    assert result.exit_code != 0
    out = result.output
    assert "not an epic" in out
    assert "no bd swarm" in out
    assert "no kickoff gate" in out
    assert "kickoff state unset" in out
    assert "missing identity label" in out
    assert "not in closed set" in out


# ---- verify: merged/closed predecessor (satisfied root) — the mid-molecule false-positive -----
#
# Once a predecessor bead merges (closes) it drops out of the default child list; its `blocks`
# edge to the successor vanishes and the successor is promoted to a root that verify then wrongly
# demands a kickoff gate for — forcing a BH_DEBUG=1 override each dispatch. verify must treat a
# root whose blocking siblings are ALL closed/merged as a satisfied root: no gate demanded, while
# still catching a genuinely ungated (never-gated) root.


def test_verify_merged_predecessor_root_needs_no_kickoff_gate(hive, monkeypatch):
    """A successor left as the only live bead after its predecessor merged is a SATISFIED root —
    verify passes with NO kickoff gate and NO BH_DEBUG override (the regression scenario)."""
    children = [
        # epic-1.1 has merged out of the molecule (closed); epic-1.2 blocked on it is now the
        # only live issue — a satisfied root, not a fresh entry point.
        _child(
            "epic-1.1",
            "scaffold",
            labels=_TRIPLET + ["model:anthropic/sonnet"],
            status="closed",
        ),
        _child(
            "epic-1.2",
            "wire it",
            labels=_TRIPLET + ["model:anthropic/sonnet"],
            deps=["epic-1.1"],
        ),
    ]
    # gate_descs=() ⇒ prove NO kickoff gate is demanded for the satisfied root.
    result = _verify(hive, monkeypatch, children=children, gate_descs=())
    assert result.exit_code == 0, result.output
    assert "✓ verified" in result.output
    assert "no kickoff gate" not in result.output


def test_verify_all_closed_molecule_validates_the_completed_graph(hive, monkeypatch):
    """A completed molecule retains its full filed graph at the done-gate instead of becoming a
    plausible empty molecule. The original root gate remains the only required kickoff gate."""
    children = [
        _child(
            "epic-1.1",
            "scaffold",
            labels=_TRIPLET + ["model:anthropic/sonnet"],
            status="closed",
        ),
        _child(
            "epic-1.2",
            "wire it",
            labels=_TRIPLET + ["model:anthropic/sonnet"],
            deps=["epic-1.1"],
            status="closed",
        ),
    ]

    result = _verify(hive, monkeypatch, children=children)

    assert result.exit_code == 0, result.output
    assert "✓ verified" in result.output
    assert "no issues: a molecule needs at least one issue" not in result.output


def test_verify_still_catches_genuinely_ungated_root_alongside_satisfied_one(hive, monkeypatch):
    """The satisfied-root allowance must NOT mask a genuinely ungated root: a fresh root with no
    predecessor and no kickoff gate still fails, naming that specific root."""
    children = [
        _child(
            "epic-1.1",
            "scaffold",
            labels=_TRIPLET + ["model:anthropic/sonnet"],
            status="closed",
        ),
        _child(
            "epic-1.2",
            "wire it",
            labels=_TRIPLET + ["model:anthropic/sonnet"],
            deps=["epic-1.1"],
        ),
        # epic-1.3 is a genuine, never-gated root (no predecessor at all).
        _child("epic-1.3", "new work", labels=_TRIPLET + ["model:anthropic/sonnet"]),
    ]
    result = _verify(hive, monkeypatch, children=children, gate_descs=())
    assert result.exit_code != 0
    assert "no kickoff gate" in result.output
    assert "epic-1.3" in result.output  # names the genuinely ungated root
    assert "epic-1.2" not in result.output  # the satisfied root is not flagged


# ---- acceptance stubs: verify warns-not-errors + check <epic> machine surface ---------------
#
# The STUB: marker (molecule.STUB_MARKER) is the --allow-stubs contract: stubbed acceptance is
# visible debt (a warning) that never flips the exit code, while genuinely MISSING acceptance
# stays an error. `check <epic> --json` is the machine surface the planner skill's batch
# acceptance-drafting mode reads bead ids from.


def test_verify_stubbed_acceptance_warns_but_exits_zero(hive, monkeypatch):
    """A child with STUB: acceptance leaves verify green (exit 0) but NEVER silently clean:
    the warning line and a stub count on the ✓ line make the debt visible."""
    children = [
        _child("epic-1.1", "scaffold", labels=_TRIPLET, acceptance="STUB: planner to replace"),
        _child("epic-1.2", "wire it", labels=_TRIPLET, deps=["epic-1.1"]),
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code == 0, result.output
    assert "✓ verified" in result.output
    assert "stubbed" in result.output
    assert "epic-1.1" in result.output  # names the stubbed child
    assert "acceptance stub(s) to replace" in result.output


def test_verify_missing_acceptance_still_errors_alongside_stub(hive, monkeypatch):
    """Stub tolerance must not soften the missing-acceptance ERROR: a molecule with one stub
    and one truly absent acceptance still fails verify."""
    children = [
        _child("epic-1.1", "scaffold", labels=_TRIPLET, acceptance="STUB: later"),
        _child("epic-1.2", "wire it", labels=_TRIPLET, deps=["epic-1.1"], acceptance=""),
    ]
    result = _verify(hive, monkeypatch, children=children)
    assert result.exit_code != 0
    assert "missing 'acceptance'" in result.output
    assert "epic-1.2" in result.output


def _check_epic(hive, monkeypatch, *, as_json=False, **kwargs):
    """Invoke `plan check epic-1` (the filed-epic mode) against a FakeBdVerify hive."""
    fb = FakeBdVerify(**kwargs)
    monkeypatch.setattr(bd_mod, "_run", fb)
    args = ["plan", "check", "epic-1"] + (["--json"] if as_json else []) + ["--hive", "myrepo"]
    return _runner.invoke(app, args)


def test_check_epic_wellformed_exits_zero(hive, monkeypatch):
    """check accepts a filed epic id and runs the verify-side convention checks."""
    result = _check_epic(hive, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "✓ valid" in result.output


def test_check_epic_json_lists_missing_acceptance_bead_ids(hive, monkeypatch):
    """check <epic> --json reports the children missing acceptance BY BEAD ID — the input the
    planner skill's batch acceptance-drafting mode consumes."""
    children = [
        _child("epic-1.1", "scaffold", labels=_TRIPLET, acceptance=""),
        _child("epic-1.2", "wire it", labels=_TRIPLET, deps=["epic-1.1"], acceptance="STUB: tbd"),
    ]
    result = _check_epic(hive, monkeypatch, as_json=True, children=children)
    assert result.exit_code != 0  # missing acceptance is an error
    payload = _json_payload(result)
    assert payload["valid"] is False
    assert payload["missing_acceptance"] == ["epic-1.1"]
    assert payload["stubbed_acceptance"] == ["epic-1.2"]
    records = {r["id"]: r["severity"] for r in payload["acceptance_problems"]}
    assert records == {"epic-1.1": "error", "epic-1.2": "warning"}


def test_check_epic_json_stub_only_stays_valid(hive, monkeypatch):
    """check <epic> --json: a stub-only molecule is valid (exit 0) with the debt listed."""
    children = [
        _child("epic-1.1", "scaffold", labels=_TRIPLET, acceptance="STUB: planner to replace"),
        _child("epic-1.2", "wire it", labels=_TRIPLET, deps=["epic-1.1"]),
    ]
    result = _check_epic(hive, monkeypatch, as_json=True, children=children)
    assert result.exit_code == 0, result.output
    payload = _json_payload(result)
    assert payload["valid"] is True
    assert payload["stubbed_acceptance"] == ["epic-1.1"]
    assert payload["missing_acceptance"] == []


def test_check_epic_unretrievable_aborts(hive, monkeypatch):
    """A non-path ref that is not a retrievable epic aborts with a clear message."""

    class FakeBdGone(FakeBdVerify):
        def __call__(self, cmd, **kwargs):
            if cmd and cmd[0] == "bd":
                return _CP(1, "", "not found")
            return super().__call__(cmd, **kwargs)

    monkeypatch.setattr(bd_mod, "_run", FakeBdGone())
    result = _runner.invoke(app, ["plan", "check", "epic-zzz", "--hive", "myrepo"])
    assert result.exit_code != 0
    assert "could not retrieve epic" in result.output


# ---- shared kickoff-gate contract and molecule ordering (moved from the retired planning
# capability's contract tests, bh-sy36q.6) ------------------------------------------------------


def test_preview_ordering_is_the_filing_compilers_graph():
    """`bh plan show` / `--dry-run` / the `plan_file` preview order a molecule through the SAME
    ``beadhive_core.MoleculeGraph`` the filing compiler lowers through (bh-sy36q.6 retired the
    root-side duplicate), and a malformed graph still raises ``ValueError``."""
    issues = [
        {"handle": "c", "deps": ["a", "b"]},
        {"handle": "a"},
        {"handle": "b", "deps": ["a"]},
    ]

    assert [issue["handle"] for issue in plan._topo_order(issues)] == ["a", "b", "c"]
    assert [issue["handle"] for issue in plan._roots(issues)] == ["a"]
    assert type(plan_filing.molecule_graph(issues)) is plan_filing._core().MoleculeGraph
    with pytest.raises(ValueError, match="cycle"):
        plan._topo_order([{"handle": "a", "deps": ["b"]}, {"handle": "b", "deps": ["a"]}])
    with pytest.raises(ValueError, match="unknown handles"):
        plan._topo_order([{"handle": "a", "deps": ["ghost"]}])
