"""bh-bqx9k2: the opt-in post-landing merge-tree probe of every active epic container.

The unit cases run real git in a scratch repository under pytest's tmp_path, with fake bead
reads, state, comments and refresh. The landing cases drive a real ``bh work merge`` / ``finish``
in the ``test_work`` scratch hive with the FakeBd store. No case reaches a real remote, bd or HQ.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import config_store, work_merge
from beadhive.modules.work.application import container_probe as probe
from test_work import (
    _TEMPLATE_EPIC,
    CONFIG_YAML,
    _batch_wt,
    _commit,
    _git,
    _minted_host_identity,
    _restored_landed_children,
    _start_epic,
    _wt,
    _wt_of,
    fakebd,
    hive,
    work,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["_minted_host_identity", "fakebd", "hive"]


# ---- unit: a scratch repository and fake seams ----------------------------------------------


def _scratch_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(home), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


class Repo:
    """A scratch repository with ``main`` and container branches, driven by real git."""

    def __init__(self, root: Path) -> None:
        self.path = root / "repo"
        self.path.mkdir()
        self.env = _scratch_env(root)
        self.calls: list[list[str]] = []
        self.run("init", "-q", "-b", "main")
        self.run("config", "user.email", "t@example.com")
        self.run("config", "user.name", "t")
        self.write("README.md", "# x\n", "chore: init")

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )

    def git(self, args) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        return self.run(*args)

    def write(self, name: str, text: str, message: str) -> None:
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        self.run("add", "-A")
        assert self.run("commit", "-qm", message).returncode == 0

    def container(self, epic: str, files: dict[str, str]) -> None:
        self.run("checkout", "-q", "-b", f"wt/bead/epic/{epic}", "main")
        for name, text in files.items():
            self.write(name, text, f"feat: {epic} {name}")
        self.run("checkout", "-q", "main")

    def tip(self, ref: str) -> str:
        return self.run("rev-parse", ref).stdout.strip()


class FakeStore:
    """Bead rows, the refresh-probe state, recorded comments and refresh calls."""

    def __init__(self, beads: dict[str, dict], upstreams: dict[str, str] | None = None) -> None:
        self.beads = beads
        self.upstreams = upstreams or {}
        self.states: dict[str, str] = {}
        self.recorded: list[tuple[str, str, str]] = []
        self.refreshed: list[str] = []
        self.refresh_status = "refreshed"

    def seams(self, repo: Repo) -> probe.Seams:
        def record(epic, state, text):
            self.states[epic] = state
            self.recorded.append((epic, state, text))

        def refresh(epic):
            self.refreshed.append(epic)
            return SimpleNamespace(status=self.refresh_status, detail=f"{self.refresh_status}!")

        return probe.Seams(
            git=repo.git,
            show=self.beads.get,
            upstream=lambda epic: self.upstreams.get(epic, "main"),
            read_state=lambda epic: self.states.get(epic, ""),
            record=record,
            refresh=refresh,
        )


def _epic(status="in_progress"):
    return {"status": status, "issue_type": "epic"}


@pytest.fixture
def landed(tmp_path):
    """Three containers, then main lands changes: one code conflict, one generated-only, one
    clean, plus one already current."""
    repo = Repo(tmp_path)
    repo.container("ep-code", {"src/app.py": "container\n"})
    repo.container("ep-gen", {"gen/schema.json": "container\n"})
    repo.container("ep-clean", {"notes.txt": "container\n"})
    repo.write("src/app.py", "main\n", "fix: main edits the app")
    repo.write("gen/schema.json", "main\n", "chore: main regenerates the schema")
    repo.container("ep-current", {})
    store = FakeStore({e: _epic() for e in ("ep-code", "ep-gen", "ep-clean", "ep-current")})
    return repo, store


def _run(repo, store, *, enabled=True, auto_refresh=False, globs=("gen/*.json",), landed=()):
    lines: list[str] = []
    policy = probe.ProbeSettings(enabled, auto_refresh, tuple(globs))
    verdicts = probe.run(policy, store.seams(repo), base="main", landed=landed, echo=lines.append)
    return {v.epic: v for v in verdicts}, "\n".join(lines)


def test_settings_are_off_by_default_and_layer_each_key_per_hive():
    assert probe.settings({}, {}) == probe.ProbeSettings()
    cfg = {"work": {"container_probe": {"enabled": True, "generated_globs": ["gen/*"]}}}
    entry = {"work": {"container_probe": {"auto_refresh": "yes", "enabled": False}}}
    assert probe.settings(cfg, entry) == probe.ProbeSettings(False, True, ("gen/*",))
    assert probe.settings(cfg, {}) == probe.ProbeSettings(True, False, ("gen/*",))


def test_disabled_probe_makes_no_git_or_bead_call():
    def boom(*_args, **_kwargs):
        raise AssertionError("an off probe must not touch git or bd")

    seams = probe.Seams(
        git=boom, show=boom, upstream=boom, read_state=boom, record=boom, refresh=boom
    )
    assert probe.run(probe.ProbeSettings(), seams, base="main", echo=boom) == []


def test_post_land_probe_is_inert_when_off_or_off_the_integration_branch(monkeypatch):
    monkeypatch.setattr(work_merge, "_container_probe_seams", lambda *a: pytest.fail("inert"))
    on = {"work": {"container_probe": {"enabled": True}}}
    land = work_merge.post_land_container_probe
    land({}, {}, "/nowhere", "main", "main", [], "h", echo=pytest.fail)
    land(on, {}, "/nowhere", "wt/bead/epic/x", "main", [], "h", echo=pytest.fail)


def test_landing_reports_each_container_and_names_conflicted_files(landed):
    repo, store = landed

    verdicts, out = _run(repo, store)

    assert verdicts["ep-code"].verdict == probe.CODE
    assert verdicts["ep-code"].paths == ("src/app.py",)
    assert verdicts["ep-gen"].verdict == probe.GENERATED
    assert verdicts["ep-gen"].paths == ("gen/schema.json",)
    assert verdicts["ep-clean"].verdict == probe.CLEAN
    assert verdicts["ep-current"].verdict == probe.CURRENT
    assert "4 active container(s)" in out
    assert "⚠ wt/bead/epic/ep-code: merging main CONFLICTS (code): src/app.py" in out
    assert "⚠ wt/bead/epic/ep-gen: merging main CONFLICTS (generated-only): gen/schema.json" in out
    assert "✓ wt/bead/epic/ep-clean: merges main cleanly (report only)" in out
    assert "✓ wt/bead/epic/ep-current: already contains main" in out


def test_conflicts_are_recorded_for_the_dispatcher_with_files_and_kind(landed):
    repo, store = landed

    _run(repo, store)

    assert store.states == {"ep-code": "code", "ep-gen": "generated", "ep-clean": "clean"}
    texts = {epic: text for epic, _state, text in store.recorded}
    assert "CONFLICTS on code:\n- src/app.py\n" in texts["ep-code"]
    assert "`bh work refresh ep-code`" in texts["ep-code"]
    assert "CONFLICTS on generated files only:\n- gen/schema.json\n" in texts["ep-gen"]
    assert "ep-current" not in texts  # nothing recorded for a container that was always current


def test_auto_refresh_off_is_report_only(landed):
    repo, store = landed
    before = {e: repo.tip(f"wt/bead/epic/{e}") for e in ("ep-code", "ep-gen", "ep-clean")}

    _run(repo, store, auto_refresh=False)

    assert store.refreshed == []
    assert {e: repo.tip(f"wt/bead/epic/{e}") for e in before} == before
    assert not any(args[0] in ("merge", "update-ref", "checkout") for args in repo.calls)


def test_auto_refresh_on_refreshes_only_the_clean_container(landed):
    repo, store = landed

    verdicts, out = _run(repo, store, auto_refresh=True)

    assert store.refreshed == ["ep-clean"]
    assert verdicts["ep-clean"].refresh == "refreshed"
    assert "✓ wt/bead/epic/ep-clean: merges main cleanly; refreshed (auto_refresh)" in out
    assert store.states["ep-clean"] == probe.CURRENT


def test_a_refused_auto_refresh_is_reported_and_never_raises(landed):
    repo, store = landed
    store.refresh_status = "dirty"

    verdicts, out = _run(repo, store, auto_refresh=True)

    assert verdicts["ep-clean"].refresh == "dirty"
    assert "⚠ wt/bead/epic/ep-clean: merges main cleanly; not refreshed: dirty!" in out


def test_an_unchanged_verdict_is_not_recorded_again(landed):
    repo, store = landed
    _run(repo, store)
    first = list(store.recorded)

    _run(repo, store)

    assert store.recorded == first


def test_closed_landed_and_nested_containers_are_not_probed(landed):
    repo, store = landed
    store.beads["ep-gen"] = _epic("closed")
    store.upstreams["ep-clean"] = "wt/bead/epic/workstream"

    verdicts, out = _run(repo, store, landed=["ep-current"])

    assert sorted(verdicts) == ["ep-code"]
    assert "1 active container(s)" in out


def test_no_generated_globs_reports_every_conflict_as_code(landed):
    repo, store = landed

    verdicts, _out = _run(repo, store, globs=())

    assert verdicts["ep-gen"].verdict == probe.CODE


def test_mixed_conflict_is_code():
    assert probe.classify(["gen/a.json", "src/b.py"], ["gen/*.json"]) == probe.CODE
    assert probe.classify(["gen/a.json"], ["gen/*.json"]) == probe.GENERATED


def test_merge_tree_output_parsing():
    oid = "a" * 40
    assert probe.parse_merge_tree(0, f"{oid}\n") == (probe.CLEAN, ())
    assert probe.parse_merge_tree(1, f"{oid}\nx.py\nx.py\ny.py\n") == ("conflict", ("x.py", "y.py"))
    assert probe.parse_merge_tree(128, "fatal: bad\n") == (probe.ERROR, ())


# ---- landing: a real bh work merge in the scratch hive ---------------------------------------


def _probe_config(hive, **section):
    body = ", ".join(f"{k}: {str(v).lower()}" for k, v in section.items())
    hive.cfg_path.write_text(
        CONFIG_YAML.replace("managed_repos:", f"  container_probe: {{{body}}}\nmanaged_repos:", 1)
    )
    config_store.clear_load_cache()


def _two_containers(hive, fakebd):
    """Containers mr-a (edits clash.txt) and mr-b (edits b.txt), then a bead mr-9 approved to
    land on main that also edits clash.txt."""
    _start_epic(hive, fakebd, "mr-a", "disp/a")
    _start_epic(hive, fakebd, "mr-b", "disp/b")
    _commit(_wt(hive, "mr-a"), "feat: container a edits clash", fname="clash.txt")
    _commit(_wt(hive, "mr-b"), "feat: container b edits b", fname="b.txt")
    fakebd.seed("mr-9", title="lands on main")
    work.claim(bead="mr-9", as_="dev/nine", hive="myrepo")
    _commit(_wt_of(hive, "mr-9"), "fix: main edits clash", fname="clash.txt")
    work.submit(bead="mr-9", as_="dev/nine", hive="myrepo")
    fakebd.resolve_review("mr-9")


def _tip(hive, ref):
    return _git("rev-parse", ref, cwd=hive.main).stdout.strip()


def _land(hive, capsys):
    capsys.readouterr()
    work.merge(bead="mr-9", hive="myrepo", rm=False, molecule=False)
    return capsys.readouterr().err


def test_bead_landing_reports_the_conflicting_container_in_its_post_steps(hive, fakebd, capsys):
    _probe_config(hive, enabled=True)
    _two_containers(hive, fakebd)
    before_b = _tip(hive, "wt/bead/epic/mr-b")

    err = _land(hive, capsys)

    assert "container probe after landing on main" in err
    assert "⚠ wt/bead/epic/mr-a: merging main CONFLICTS (code): clash.txt" in err
    assert "✓ wt/bead/epic/mr-b: merges main cleanly (report only)" in err
    assert _tip(hive, "wt/bead/epic/mr-b") == before_b  # auto_refresh off: report only
    assert fakebd.states["mr-a"]["refresh-probe"] == "code"
    assert fakebd.did("comments", "add", "mr-a")
    assert fakebd.beads["mr-9"]["status"] == "closed"


def test_auto_refresh_writes_the_canonical_lifecycle_bubble(hive, fakebd, capsys):
    _probe_config(hive, enabled=True, auto_refresh=True)
    _two_containers(hive, fakebd)
    before_a = _tip(hive, "wt/bead/epic/mr-a")
    before_b = _tip(hive, "wt/bead/epic/mr-b")

    err = _land(hive, capsys)

    branch = "wt/bead/epic/mr-b"
    subject = _git("log", "-1", "--format=%s", branch, cwd=hive.main).stdout.strip()
    parents = _git("show", "-s", "--format=%P", branch, cwd=hive.main).stdout.split()
    assert subject == f"chore(merge): refresh {branch} from main"
    assert parents == [before_b, _tip(hive, "main")]
    assert "✓ wt/bead/epic/mr-b: merges main cleanly; refreshed (auto_refresh)" in err
    assert _tip(hive, "wt/bead/epic/mr-a") == before_a  # a conflicting container is never merged


def test_probe_off_by_default_prints_nothing(hive, fakebd, capsys):
    _two_containers(hive, fakebd)

    err = _land(hive, capsys)

    assert "container probe" not in err
    assert "refresh-probe" not in fakebd.states.get("mr-a", {})


def test_molecule_finish_probes_the_other_containers_not_its_own(hive, fakebd, capsys):
    _restored_landed_children(hive, fakebd, _TEMPLATE_EPIC, count=1)
    _probe_config(hive, enabled=True)
    _start_epic(hive, fakebd, "mr-b", "disp/b")
    _commit(_wt(hive, "mr-b"), "feat: container b edits child one", fname="child-1.txt")
    work.submit(bead=_TEMPLATE_EPIC, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(_TEMPLATE_EPIC)
    capsys.readouterr()

    work.finish(epic=_TEMPLATE_EPIC, hive="myrepo")

    err = capsys.readouterr().err
    assert fakebd.beads[_TEMPLATE_EPIC]["status"] == "closed"
    assert "1 active container(s)" in err
    assert "⚠ wt/bead/epic/mr-b: merging main CONFLICTS (code): child-1.txt" in err
    assert f"wt/bead/epic/{_TEMPLATE_EPIC}:" not in err


def test_batch_landing_on_main_reports_the_conflicting_container(hive, fakebd, capsys):
    _probe_config(hive, enabled=True)
    _start_epic(hive, fakebd, "mr-a", "disp/a")
    _commit(_wt(hive, "mr-a"), "feat: container a edits clash", fname="clash.txt")
    for bead in ("mr-7", "mr-8"):
        fakebd.seed(bead, title=bead, labels=["batch:pair"])
    work.claim(bead="", as_="", group="mr-7,mr-8", hive="myrepo")
    batch = _batch_wt(hive, "pair")
    _commit(batch, "fix: mr-7 edits clash", fname="clash.txt")
    _commit(batch, "fix: mr-8 edits other", fname="other.txt")
    work.submit(bead="", group="mr-7,mr-8", hive="myrepo")
    fakebd.resolve_review("mr-7")
    capsys.readouterr()

    work.merge(bead="", group="mr-7,mr-8", hive="myrepo")

    err = capsys.readouterr().err
    assert fakebd.beads["mr-7"]["status"] == "closed"
    assert "⚠ wt/bead/epic/mr-a: merging main CONFLICTS (code): clash.txt" in err
