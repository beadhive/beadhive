"""The exact-tree finish at the land (bh-g17egp; trust ADR Amendment S1B, 1b.3 steps 2-9).

Real git in a temporary hive (the ``hive`` / ``fakebd`` fixtures of ``test_work``), a faked
``bd``, no network.  The remote side is a seam, not a service: a finish candidate's gate run
(``selective_validation.run`` with a candidate) answers the accepted key ``alpha`` as a remote
acceptance -- it never runs locally and leaves no local record -- and runs ``beta`` locally
through the finish's own runner (a clean checkout of M); the re-verification at use reads
``beta`` back from the local ledger and looks ``alpha`` up through a planted boundary read
filter.  Every other validation run (today's finish, the ``postland`` stale arm) is the real
one.  Planted dummy values only.

| Check | Expected | Tests |
|---|---|---|
| Landed tree on the accept path | equals attested T_M; landed commit is M |
  ``test_the_accept_path_lands_m_whose_tree_is_the_attested_tree`` |
| main or container moved before the slot | M not landed; today's finish; no remote verdict |
  ``test_a_moved_main_or_container_falls_back_with_no_remote_verdict_consulted`` |
| update-ref refused (tip moved after the check) | nothing landed; fallback |
  ``test_a_refused_compare_and_swap_lands_nothing_and_falls_back`` |
| main clone on another branch | main checked out first; a refused checkout lands nothing |
  ``test_the_main_clone_on_another_branch_is_put_on_main_before_the_swap`` and
  ``test_a_refused_checkout_lands_nothing_and_falls_back`` |
| Container behind main | lands with no postland, no local run of an accepted key |
  ``test_the_accept_path_lands_m_whose_tree_is_the_attested_tree`` |
| Fallback and shadow variants | still run the postland stale arm |
  ``test_a_moved_main_or_container_falls_back_with_no_remote_verdict_consulted`` and
  ``test_the_shadow_variant_returns_without_waiting_and_records_s5`` |
| Tree update refused after the swap | loud error; ref at M; no silent half-land |
  ``test_a_tree_update_refused_after_the_swap_is_loud_and_leaves_the_ref_at_m`` |
| Re-verify at use fails (TTL, removed pin) | fallback |
  ``test_a_failed_reverification_at_use_falls_back`` |
| The landed tree is the attested T_M (seam review) | M's tree checked against T_M before use |
  ``test_the_land_needs_m_to_hold_the_validated_tree`` |
| Shadow variant | returns without waiting; opens a shadow entry; local finish unchanged |
  ``test_the_shadow_variant_returns_without_waiting_and_records_s5`` (the entry itself:
  ``test_validation_finish_exact_router.py::test_the_shadow_dispatch_opens_*``) |
| conservative / pr / loose / shared hive, nested epic, override | no candidate |
  ``test_an_ineligible_finish_builds_no_candidate`` and
  ``test_a_conservative_finish_is_todays_finish`` |
| Scratch merge vs ``merge_no_ff`` on the same inputs | same tree (S5) |
  ``test_the_scratch_merge_and_merge_no_ff_write_the_same_tree`` |
| finish-exact not configured | finish byte-for-byte today |
  ``test_not_configured_reads_nothing_and_builds_nothing`` and
  ``test_not_configured_finish_is_todays_finish`` |
"""

from __future__ import annotations

import dataclasses
import itertools
import json
from types import SimpleNamespace

import pytest
import typer
from tests.test_work import (
    _CP,
    CONFIG_YAML,
    _commit,
    _git,
    _minted_host_identity,
    _restored_two_bead_molecule,
    fakebd,
    hive,
)

from beadhive import (
    config_store,
    private_paths,
    selective_validation,
    validation_ledger,
    work,
    worktree,
)
from beadhive.bootstrap.impact import attest_keys
from beadhive.modules.work.application import finish_exact as work_finish_exact

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

# The fixtures this module reuses by name.
_FIXTURES = (_minted_host_identity, fakebd, hive)

EPIC = "mr-1"
CONTAINER = f"wt/bead/epic/{EPIC}"
DIGEST = "a" * 64
ACCEPT = (
    "  validation_trust:\n"
    "    gh-m:\n"
    "      type: gh-actions\n"
    "      mode: accept\n"
    "      accept_at: [submit, finish-exact]\n"
    "      accept_keys: [alpha]\n"
    f'      validator_digests: ["{DIGEST}"]\n'
)
SHADOW = (
    "  validation_trust:\n"
    "    gh-m:\n"
    "      type: gh-actions\n"
    "      mode: shadow\n"
    "      shadow_at: [finish-exact]\n"
)


def _configure(hive, log, trust: str = ACCEPT) -> None:
    """The key model with two cheap observable keys (``alpha``, ``beta``), plus ``trust``."""
    alpha = json.dumps(f"sh -c 'echo alpha >> {log}'")
    beta = json.dumps(f"sh -c 'echo beta >> {log}'")
    block = (
        '  review_gate: "human"\n'
        "  gate: {model: keys}\n"
        "  attest:\n"
        "    impact: {backend: native-full}\n"
        '    drift_check: "true"\n'
        "    keys:\n"
        f"      - {{name: alpha, cmd: {alpha}}}\n"
        f"      - {{name: beta, cmd: {beta}}}\n" + trust
    )
    hive.cfg_path.write_text(CONFIG_YAML.replace('  review_gate: "human"\n', block))
    config_store.clear_load_cache()


def _sha(hive, rev: str) -> str:
    return _git("rev-parse", rev, cwd=hive.main).stdout.strip()


def _on_main(hive) -> None:
    _git("checkout", "-q", "main", cwd=hive.main)


def _advance_main(hive, fname="main_advance.txt") -> str:
    """A commit on main the container does not have (the container is now behind main)."""
    _on_main(hive)
    _commit(hive.main, "feat: concurrent", fname=fname)
    return _sha(hive, "main")


class Reuse:
    """The planted boundary read filter at ``finish-exact``: ``hit`` or ``None`` per lookup."""

    boundary = "finish-exact"

    def __init__(self, hit=True) -> None:
        self.hit = hit
        self.looked: list[tuple] = []

    def lookup(self, key, cmd_hash, tree):
        self.looked.append((key, cmd_hash, tree))
        return SimpleNamespace(key=key) if self.hit else None


class Gate:
    """The ``selective_validation.run`` seam (module docstring).  ``calls`` keeps every run's
    keywords in order; ``after`` runs once a candidate run returns (to move refs, etc.)."""

    def __init__(self, monkeypatch, reuse: Reuse, *, accepted=("alpha",), rc=0, after=None):
        self.calls: list[dict] = []
        self.order: list[str] = []
        self.reuse = reuse
        real_run = selective_validation.run
        real_reuse = selective_validation._attested_reuse

        def run(entry, cfg, **kw):
            self.calls.append(kw)
            self.order.append(f"run:{kw.get('phase')}")
            if kw.get("candidate") is None:
                return real_run(entry, cfg, **kw)
            outcomes = kw["outcomes"]
            for key in attest_keys(selective_validation.config.attest_config(cfg, entry)):
                outcomes[key.name] = 0 if key.name in accepted else kw["runner"](key.cmd)
            if after is not None:
                after()
            return rc if all(v == 0 for v in outcomes.values()) else 1

        def attested_reuse(entry, cfg, phase, target_ref, candidate=None):
            if candidate is None:
                return real_reuse(entry, cfg, phase, target_ref)
            return self.reuse

        monkeypatch.setattr(selective_validation, "run", run)
        monkeypatch.setattr(selective_validation, "_attested_reuse", attested_reuse)

    @property
    def candidate(self):
        (found,) = [kw["candidate"] for kw in self.calls if kw.get("candidate") is not None]
        return found

    def phases(self) -> list[tuple]:
        return [(kw.get("phase"), kw.get("candidate") is not None) for kw in self.calls]


def _ready(hive, fakebd, log, trust=ACCEPT, *, behind=True):
    """A two-bead molecule ready to finish; with ``behind`` main has moved past the container."""
    _restored_two_bead_molecule(hive, fakebd, EPIC)
    fakebd.beads[EPIC]["issue_type"] = "epic"
    advanced = _advance_main(hive) if behind else ""
    _configure(hive, log, trust)
    return advanced


def _lines(log) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def _tree(hive, rev: str) -> str:
    return _sha(hive, f"{rev}^{{tree}}")


# ---- the accept path ---------------------------------------------------------------------------


def test_the_accept_path_lands_m_whose_tree_is_the_attested_tree(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    p = _ready(hive, fakebd, log)  # the container is behind main: today's `stale` is true
    c = _sha(hive, CONTAINER)
    gate = Gate(hive.monkeypatch, Reuse())

    work.finish(epic=EPIC, hive="myrepo")

    m = gate.candidate
    # the landed commit is M, a --no-ff merge of C onto P, and its tree is T_M ...
    assert _sha(hive, "main") == m.merge and (m.parent, m.container, m.epic) == (p, c, EPIC)
    assert _sha(hive, "main^1") == p and _sha(hive, "main^2") == c
    assert _git("log", "-1", "--format=%s", "main", cwd=hive.main).stdout.strip() == (
        f"chore(merge): molecule {EPIC}"
    )
    # ... the tree the accepted key was re-verified against at use, and the tree beta ran on
    (looked,) = gate.reuse.looked
    assert looked[0] == "alpha" and looked[2] == _tree(hive, "main")
    # one validation only: M's; no postland stale arm, no local run of the accepted key
    assert gate.phases() == [("molecule", True)]
    assert _lines(log) == ["beta"]
    # the main clone is on main, clean, with M's files
    assert _git("symbolic-ref", "HEAD", cwd=hive.main).stdout.strip() == "refs/heads/main"
    assert _git("status", "--porcelain", "--untracked-files=no", cwd=hive.main).stdout == ""
    assert (hive.main / "main_advance.txt").exists() and (hive.main / "change.txt").exists()
    # bookkeeping as today; M's temp ref is gone with its run
    assert fakebd.beads[EPIC]["status"] == "closed"
    assert not worktree._branch_exists(hive.main, CONTAINER)
    assert _git("for-each-ref", "refs/bh/finish-exact/", cwd=hive.main).stdout == ""
    out = capsys.readouterr().out
    assert "landed M" in out and "postland stale arm is skipped" in out


def test_a_gate_opened_on_the_epic_while_m_is_validated_stops_the_accept_land(
    hive, fakebd, tmp_path, capsys
):
    _ready(hive, fakebd, tmp_path / "attest.log")
    before = _sha(hive, "main")
    opened = {"id": "x-sec", "status": "open"}
    opened["description"] = f"Ad-hoc gate blocking {EPIC}\n\nReason: security: scan"
    Gate(hive.monkeypatch, Reuse(), after=lambda: fakebd.gates.append(opened))

    with pytest.raises(typer.Exit):
        work.finish(epic=EPIC, hive="myrepo")

    assert "security gate x-sec" in capsys.readouterr().err
    assert _sha(hive, "main") == before and fakebd.beads[EPIC]["status"] != "closed"


def test_the_accept_path_records_no_local_verdict_for_the_accepted_key(hive, fakebd, tmp_path):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    gate = Gate(hive.monkeypatch, Reuse())
    work.finish(epic=EPIC, hive="myrepo")
    keys = {k["name"]: k for k in _catalog(hive)}
    assert _verdict_state(hive, "main", keys["alpha"]) == "absent"  # the D4 invariant
    assert _verdict_state(hive, "main", keys["beta"]) == "current"
    assert gate.candidate.merge == _sha(hive, "main")


def _catalog(hive) -> list[dict]:
    cfg = work.config.load()
    entry = worktree.locate(cfg, "myrepo", EPIC)[0]
    return [
        {"name": key.name, "key": key, "entry": entry}
        for key in attest_keys(selective_validation.config.attest_config(cfg, entry))
    ]


def _verdict_state(hive, rev, item) -> str:
    return validation_ledger.key_verdict(item["entry"], rev, item["key"]).state


@pytest.mark.parametrize("attested", [True, False], ids=["accepted", "no-longer-verifies"])
def test_a_landed_m_that_was_never_closed_is_proven_by_its_own_candidate(
    hive, fakebd, tmp_path, attested
):
    """bh-fb9e9r: M landed, the finish died before the close. The re-run asks for the proof M
    landed on: the accepted key's attestation for that candidate and the local key's verdict.
    With both nothing runs; an attestation that no longer verifies leaves the validation owed."""
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    real_run = selective_validation.run
    gate = Gate(hive.monkeypatch, Reuse())
    with hive.monkeypatch.context() as died:

        def die(*_args, **_kwargs):
            raise KeyboardInterrupt

        died.setattr(work.work_logic, "close_merged_outcome", die)
        with pytest.raises(KeyboardInterrupt):
            work.finish(epic=EPIC, hive="myrepo")
    m = gate.candidate
    assert _sha(hive, "main") == m.merge and fakebd.beads[EPIC]["status"] != "closed"
    asked = []

    def attested_reuse(entry, cfg, phase, target_ref, candidate=None):
        asked.append((phase, candidate))
        hit = SimpleNamespace(entry=SimpleNamespace(name="gh-m"), binding=None)
        found = hit if attested and candidate is not None else None
        return SimpleNamespace(boundary="finish-exact", lookup=lambda *_a: found)

    hive.monkeypatch.setattr(selective_validation, "run", real_run)
    hive.monkeypatch.setattr(selective_validation, "_attested_reuse", attested_reuse)

    work.finish(epic=EPIC, hive="myrepo")

    assert ("molecule", m) in asked
    assert _lines(log) == (["beta"] if attested else ["beta", "alpha"])
    assert fakebd.beads[EPIC]["status"] == "closed" and _sha(hive, "main") == m.merge


# ---- fallbacks ---------------------------------------------------------------------------------


def _assert_todays_finish(hive, fakebd, gate, m, *, stale: bool) -> None:
    """Today's land happened: C validated without a candidate, merged by merge_no_ff (not M),
    and the postland stale arm ran when main had moved under the container."""
    assert _sha(hive, "main") != m.merge
    phases = gate.phases()
    assert ("molecule", False) in phases
    assert (("postland", False) in phases) is stale
    assert _git("log", "-1", "--format=%s", "main", cwd=hive.main).stdout.strip() == (
        f"chore(merge): molecule {EPIC}"
    )
    assert fakebd.beads[EPIC]["status"] == "closed"


@pytest.mark.parametrize("moved", ["main", "container"])
def test_a_moved_main_or_container_falls_back_with_no_remote_verdict_consulted(
    hive, fakebd, tmp_path, capsys, moved
):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)

    def move():
        if moved == "main":
            _commit(hive.main, "feat: raced onto main", fname="raced.txt")
        else:
            tree = _tree(hive, CONTAINER)
            late = _git(
                "commit-tree", tree, "-p", CONTAINER, "-m", "feat: late", cwd=hive.main
            ).stdout.strip()
            _git("update-ref", f"refs/heads/{CONTAINER}", late, cwd=hive.main)

    gate = Gate(hive.monkeypatch, Reuse(), after=move)
    work.finish(epic=EPIC, hive="myrepo")

    m = gate.candidate
    assert gate.reuse.looked == []  # no remote verdict consulted: re-verify never ran
    _assert_todays_finish(hive, fakebd, gate, m, stale=True)
    assert not _ancestor(hive, m.merge, "main")
    assert f"{moved if moved == 'main' else CONTAINER} moved" in capsys.readouterr().err


def _ancestor(hive, rev, of) -> bool:
    from beadhive.run import run as real_run

    res = real_run(
        ["git", "-C", str(hive.main), "merge-base", "--is-ancestor", rev, of],
        check=False,
        capture=True,
    )
    return res.returncode == 0


def _intercept(monkeypatch, when, then):
    """Wrap ``work_finish_exact._git``: ``then(args)`` runs (and may answer) when ``when(args)``."""
    real = work_finish_exact._git

    def git(api, cwd, *args):
        if when(args):
            answer = then(args)
            if answer is not None:
                return answer
        return real(api, cwd, *args)

    monkeypatch.setattr(work_finish_exact, "_git", git)


def test_a_refused_compare_and_swap_lands_nothing_and_falls_back(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    _on_main(hive)
    gate = Gate(hive.monkeypatch, Reuse())
    raced: list[str] = []

    def race(_args):  # a writer outside bh moves main between the check and the swap
        if not raced:
            _commit(hive.main, "feat: outside writer", fname="outside.txt")
            raced.append(_sha(hive, "main"))

    _intercept(
        hive.monkeypatch, lambda a: a[:1] == ("update-ref",) and "refs/heads/main" in a, race
    )
    work.finish(epic=EPIC, hive="myrepo")

    m = gate.candidate
    assert not _ancestor(hive, m.merge, "main")  # nothing landed by the swap
    assert _sha(hive, "main^1") == raced[0]  # today's land sits on the outside writer's commit
    _assert_todays_finish(hive, fakebd, gate, m, stale=True)
    assert "compare-and-swap was refused" in capsys.readouterr().err


def test_the_main_clone_on_another_branch_is_put_on_main_before_the_swap(hive, fakebd, tmp_path):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    _git("checkout", "-q", "-b", "side", "main~1", cwd=hive.main)  # another branch, not main
    side = _sha(hive, "side")
    side_files = sorted(p.name for p in hive.main.iterdir())
    order: list[str] = []
    _intercept(
        hive.monkeypatch,
        lambda a: (
            a[:1] in (("checkout",), ("read-tree",))
            or (a[:1] == ("update-ref",) and "refs/heads/main" in a)
        ),
        lambda a: order.append(a[0]),
    )
    gate = Gate(hive.monkeypatch, Reuse())

    work.finish(epic=EPIC, hive="myrepo")

    assert _sha(hive, "main") == gate.candidate.merge
    assert order == ["checkout", "update-ref", "read-tree"]  # main first, then the swap
    assert _git("symbolic-ref", "HEAD", cwd=hive.main).stdout.strip() == "refs/heads/main"
    assert _sha(hive, "side") == side  # the other branch is untouched
    assert side_files  # it had a working tree; the tree update ran on main's, not side's
    assert _git("status", "--porcelain", "--untracked-files=no", cwd=hive.main).stdout == ""


def test_a_refused_checkout_lands_nothing_and_falls_back(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    _git("checkout", "-q", "-b", "side", "main", cwd=hive.main)
    swaps: list = []
    _intercept(
        hive.monkeypatch,
        lambda a: a[:1] in (("checkout",), ("update-ref",), ("read-tree",)),
        lambda a: (
            _CP(1, "", "error: checkout refused (planted)")
            if a[0] == "checkout"
            else swaps.append(a)
        ),
    )
    gate = Gate(hive.monkeypatch, Reuse())

    work.finish(epic=EPIC, hive="myrepo")

    m = gate.candidate
    assert not [a for a in swaps if "refs/heads/main" in a]  # no swap, no tree update
    assert not any(a[0] == "read-tree" for a in swaps)
    assert not _ancestor(hive, m.merge, "main")
    _assert_todays_finish(hive, fakebd, gate, m, stale=True)
    assert "cannot check out main" in capsys.readouterr().err


def test_a_tree_update_refused_after_the_swap_is_loud_and_leaves_the_ref_at_m(
    hive, fakebd, tmp_path, capsys
):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    _on_main(hive)

    def plant(_args):  # an untracked file appears where M brings a tracked one
        (hive.main / "change.txt").write_text("local, untracked\n")

    _intercept(hive.monkeypatch, lambda a: a[:1] == ("update-index",), plant)
    gate = Gate(hive.monkeypatch, Reuse())

    with pytest.raises(typer.Exit) as exc:
        work.finish(epic=EPIC, hive="myrepo")

    assert exc.value.exit_code == 1
    m = gate.candidate
    assert _sha(hive, "main") == m.merge  # the land stands: the ref is at M
    err = capsys.readouterr().err
    assert "✗✗ finish-exact" in err and "the land stands" in err and "read-tree -m -u" in err
    # never silent: no bookkeeping claims a finished land
    assert fakebd.beads[EPIC]["status"] != "closed"
    assert worktree._branch_exists(hive.main, CONTAINER)
    assert gate.phases() == [("molecule", True)]  # and no fallback re-landed anything


def test_an_ignored_file_that_appeared_during_the_gate_is_not_written_over(
    hive, fakebd, tmp_path, capsys
):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    _on_main(hive)
    head = _sha(hive, "main")
    reverify = selective_validation.reverify_finish

    def plant_then_reverify(*args, **kwargs):  # the gate has run; nothing is written yet
        (hive.main / ".git" / "info" / "exclude").write_text("change.txt\n")
        (hive.main / "change.txt").write_text("dummy-only-copy\n")
        return reverify(*args, **kwargs)

    hive.monkeypatch.setattr(selective_validation, "reverify_finish", plant_then_reverify)
    Gate(hive.monkeypatch, Reuse())

    with pytest.raises(typer.Exit):  # today's finish refuses over the same file
        work.finish(epic=EPIC, hive="myrepo")

    assert (hive.main / "change.txt").read_text() == "dummy-only-copy\n"
    assert _sha(hive, "main") == head
    said = capsys.readouterr().err
    assert "change.txt (ignored, so git status does not show it)" in said
    assert "M not landed" in said


@pytest.mark.parametrize("why", ["ttl-or-removed-pin", "column-removed"])
def test_a_failed_reverification_at_use_falls_back(hive, fakebd, tmp_path, capsys, why):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)

    def unconfigure():  # the operator removes finish-exact while the finish waits
        _configure(hive, log, ACCEPT.replace("[submit, finish-exact]", "[submit]"))

    gate = Gate(
        hive.monkeypatch,
        Reuse(hit=why != "ttl-or-removed-pin"),
        after=unconfigure if why == "column-removed" else None,
    )
    work.finish(epic=EPIC, hive="myrepo")

    m = gate.candidate
    assert not _ancestor(hive, m.merge, "main")
    _assert_todays_finish(hive, fakebd, gate, m, stale=True)
    err = capsys.readouterr().err
    if why == "column-removed":
        assert "no longer in accept_at" in err and gate.reuse.looked == []
    else:
        assert "does not re-verify now" in err


def test_the_land_needs_m_to_hold_the_validated_tree(hive, fakebd, tmp_path, capsys):
    """Seam review follow-up: the candidate carries no tree, so the finish carries T_M from the
    build and refuses to land a commit whose tree is not it (checked before any re-verify)."""
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    real = work_finish_exact.prepare

    def prepare(*args, **kwargs):
        return dataclasses.replace(real(*args, **kwargs), tree="f" * 40)

    hive.monkeypatch.setattr(work_finish_exact, "prepare", prepare)
    gate = Gate(hive.monkeypatch, Reuse())
    work.finish(epic=EPIC, hive="myrepo")
    m = gate.candidate
    assert not _ancestor(hive, m.merge, "main") and gate.reuse.looked == []
    _assert_todays_finish(hive, fakebd, gate, m, stale=True)
    assert "is not the validated tree T_M" in capsys.readouterr().err


def test_a_red_tree_m_falls_back(hive, fakebd, tmp_path):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log)
    gate = Gate(hive.monkeypatch, Reuse(), rc=1)
    work.finish(epic=EPIC, hive="myrepo")
    _assert_todays_finish(hive, fakebd, gate, gate.candidate, stale=True)
    assert gate.reuse.looked == []


def test_a_conflicting_candidate_takes_todays_conflict_path(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    _restored_two_bead_molecule(hive, fakebd, EPIC)
    fakebd.beads[EPIC]["issue_type"] = "epic"
    _on_main(hive)
    _commit(hive.main, "feat: main's own change.txt", fname="change.txt")
    before = _sha(hive, "main")
    _configure(hive, log)
    gate = Gate(hive.monkeypatch, Reuse())

    with pytest.raises(typer.Exit):
        work.finish(epic=EPIC, hive="myrepo")

    assert _sha(hive, "main") == before and gate.calls == []  # nothing validated or landed
    assert fakebd.states[EPIC]["review"] == "changes-requested"
    assert "molecule merge failed" in capsys.readouterr().err
    assert _git("for-each-ref", "refs/bh/finish-exact/", cwd=hive.main).stdout == ""


# ---- the shadow variant ------------------------------------------------------------------------


@pytest.mark.parametrize("behind", [False, True], ids=["unmoved", "container-behind"])
def test_the_shadow_variant_returns_without_waiting_and_records_s5(
    hive, fakebd, tmp_path, capsys, behind
):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log, SHADOW, behind=behind)
    gate = Gate(hive.monkeypatch, Reuse())
    sent: list = []

    def dispatch(entry, cfg, **kw):
        sent.append(kw)
        gate.order.append("dispatch")
        return "shadow of M sent (refs/heads/validate/x); not waiting"

    hive.monkeypatch.setattr(selective_validation, "dispatch_finish_shadow", dispatch)

    work.finish(epic=EPIC, hive="myrepo")

    (kw,) = sent
    m = kw["candidate"]
    assert kw["head_rev"] == f"refs/bh/finish-exact/{EPIC}" and kw["target_ref"] == "main"
    # dispatched, never waited on: no run of M at all; the local finish is today's
    assert gate.order[0] == "dispatch"
    assert gate.phases() == [("molecule", False)] + ([("postland", False)] if behind else [])
    assert _sha(hive, "main") != m.merge and _tree(hive, "main") == _tree(hive, m.merge)
    assert _sha(hive, "main^2") == m.container
    assert fakebd.beads[EPIC]["status"] == "closed"
    # S5: today's land wrote T_M
    root = private_paths.git_private_root(hive.main) / "validation" / "finish-exact"
    (record_path,) = root.glob(f"{EPIC}-*.json")
    record = json.loads(record_path.read_text())
    assert record["equal"] is True and record["base_moved"] is False
    assert record["tree"] == _tree(hive, "main") == record["landed_tree"]
    assert "equals T_M" in capsys.readouterr().out
    # M stays reachable for its shadow run
    assert _sha(hive, f"refs/bh/finish-exact/{EPIC}") == m.merge


def test_a_later_finish_sweeps_a_temp_ref_whose_run_ended(hive, fakebd, tmp_path):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log, SHADOW, behind=False)
    stale = "refs/bh/finish-exact/mr-9"
    _git("update-ref", stale, "main", cwd=hive.main)
    Gate(hive.monkeypatch, Reuse())
    hive.monkeypatch.setattr(
        selective_validation, "dispatch_finish_shadow", lambda *a, **k: "no shadow of M sent"
    )
    work.finish(epic=EPIC, hive="myrepo")
    refs = _git("for-each-ref", "--format=%(refname)", "refs/bh/", cwd=hive.main).stdout.split()
    assert refs == [f"refs/bh/finish-exact/{EPIC}"]  # mr-9's run ended (routing off): swept


# ---- eligibility -------------------------------------------------------------------------------


class _Explode:
    """An ``api`` that fails any read: proves the unconfigured path reads nothing."""

    def __getattr__(self, name):
        raise AssertionError(f"read api.{name} with finish-exact not configured")


def _prepare(api, cfg, **over):
    kwargs = {
        "epic": EPIC,
        "mol_branch": CONTAINER,
        "base": "main",
        "integration": "main",
        "shared": False,
        "override": None,
        "mode": "relaxed",
        "identity": lambda: (_ for _ in ()).throw(AssertionError("identity read")),
    }
    kwargs.update(over)
    return work_finish_exact.prepare(api, cfg, {}, "/nonexistent", **kwargs)


@pytest.mark.parametrize(
    "cfg",
    [
        {},
        {"work": {}},
        {"work": {"validation_trust": {"gh-m": {"type": "gh-actions", "mode": "off"}}}},
        {"work": {"validation_trust": {"gh-m": {"mode": "accept", "accept_at": ["submit"]}}}},
        {"work": {"validation_trust": {"gh-m": {"mode": "off", "shadow_at": ["finish-exact"]}}}},
    ],
    ids=["no-config", "no-trust", "mode-off", "submit-only", "off-with-shadow-at"],
)
def test_not_configured_reads_nothing_and_builds_nothing(cfg):
    assert work_finish_exact.configured_variant(cfg) is None
    assert _prepare(_Explode(), cfg) is None


@pytest.mark.parametrize(
    ("rule", "variant"),
    [
        ({"mode": "accept", "accept_at": ["submit", "finish-exact"]}, "accept"),
        ({"mode": "accept", "accept_at": ["submit"], "shadow_at": ["finish-exact"]}, "shadow"),
        ({"mode": "shadow", "shadow_at": ["finish-exact"]}, "shadow"),
        ({"mode": "shadow", "accept_at": ["submit", "finish-exact"]}, "shadow"),
    ],
)
def test_the_configured_variant(rule, variant):
    assert work_finish_exact.configured_variant({"work": {"validation_trust": {"e": rule}}}) == (
        variant
    )


class _Api:
    """A configured hive's ``api`` for :func:`work_finish_exact.prepare`; every gate open."""

    def __init__(self, **settings) -> None:
        values = {
            "landing": "local",
            "bypass": False,
            "selective": True,
            "model": "keys",
            **settings,
        }
        self.built: list = []
        self.config = SimpleNamespace(
            work_landing=lambda cfg, entry: values["landing"],
            validation_bypass_enabled=lambda cfg, entry: values["bypass"],
            gate_model=lambda cfg, entry: values["model"],
        )
        self.selective_validation = SimpleNamespace(
            configured=lambda cfg, entry: values["selective"],
            finish_in_flight=lambda entry, cfg, epic: values.get("in_flight", ""),
        )
        self.worktree = SimpleNamespace(
            scratch_merge_no_ff=lambda *a, **k: self.built.append(a),
            MergePreconditionError=RuntimeError,
        )
        self.typer = SimpleNamespace(echo=lambda *a, **k: None)


ACCEPTING = {
    "work": {"validation_trust": {"e": {"mode": "accept", "accept_at": ["submit", "finish-exact"]}}}
}


@pytest.mark.parametrize(
    ("settings", "over"),
    [
        ({}, {"mode": "conservative"}),
        ({}, {"mode": "loose"}),
        ({"landing": "pr"}, {}),
        ({}, {"shared": True}),
        ({}, {"base": "wt/bead/epic/parent"}),  # a nested epic's finish into its container
        ({}, {"override": object()}),
        ({"bypass": True}, {}),
        ({"selective": False}, {}),
        ({"model": "legacy"}, {}),
        ({"in_flight": "a finish-exact request for mr-1 is already in the route ledger"}, {}),
    ],
    ids=[
        "conservative",
        "loose",
        "pr",
        "shared",
        "nested-epic",
        "override",
        "bypass",
        "no-selective",
        "legacy-model",
        "second-finish",
    ],
)
def test_an_ineligible_finish_builds_no_candidate(settings, over):
    api = _Api(**settings)
    assert _prepare(api, ACCEPTING, **over) is None
    assert api.built == []


def test_a_conservative_finish_is_todays_finish(hive, fakebd, tmp_path):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log, ACCEPT + "  validation: conservative\n")
    scratch: list = []
    hive.monkeypatch.setattr(worktree, "scratch_merge_no_ff", lambda *a, **k: scratch.append(a))
    gate = Gate(hive.monkeypatch, Reuse())
    work.finish(epic=EPIC, hive="myrepo")
    assert scratch == [] and gate.phases() == [("molecule", False), ("postland", False)]
    assert all("candidate" not in kw and "outcomes" not in kw for kw in gate.calls)
    assert fakebd.beads[EPIC]["status"] == "closed"


def test_not_configured_finish_is_todays_finish(hive, fakebd, tmp_path, capsys):
    log = tmp_path / "attest.log"
    _ready(hive, fakebd, log, trust="")
    scratch: list = []
    hive.monkeypatch.setattr(worktree, "scratch_merge_no_ff", lambda *a, **k: scratch.append(a))
    gate = Gate(hive.monkeypatch, Reuse())
    work.finish(epic=EPIC, hive="myrepo")
    captured = capsys.readouterr()
    assert scratch == [] and "finish-exact" not in captured.out + captured.err
    assert gate.phases() == [("molecule", False), ("postland", False)]
    assert all("candidate" not in kw and "outcomes" not in kw for kw in gate.calls)
    assert _git("for-each-ref", "refs/bh/", cwd=hive.main).stdout == ""


# ---- S5: the scratch merge is the land's merge ---------------------------------------------------


def test_the_scratch_merge_and_merge_no_ff_write_the_same_tree(hive, fakebd):
    _restored_two_bead_molecule(hive, fakebd, EPIC)
    _advance_main(hive)  # a real three-way merge, not a fast-forward tree
    entry = worktree.locate(work.config.load(), "myrepo", EPIC)[0]
    p, c = _sha(hive, "main"), _sha(hive, CONTAINER)
    identity = {"name": "dev/default", "email": "agents@test.dev"}
    scratch = worktree.scratch_merge_no_ff(
        entry, CONTAINER, p, message=f"chore(merge): molecule {EPIC}", **identity
    )
    assert scratch.returncode == 0 and (scratch.parent, scratch.container) == (p, c)
    assert _sha(hive, "main") == p  # building M moved no branch
    rc, _out = worktree.merge_no_ff(
        entry, CONTAINER, "main", message=f"chore(merge): molecule {EPIC}", **identity
    )
    assert rc == 0
    assert _tree(hive, "main") == scratch.tree  # the same tree on the same inputs
    assert _git("log", "-1", "--format=%s%n%an <%ae>", "main", cwd=hive.main).stdout == (
        _git("log", "-1", "--format=%s%n%an <%ae>", scratch.commit, cwd=hive.main).stdout
    )
    assert [_sha(hive, "main^1"), _sha(hive, "main^2")] == [p, c]


def test_the_merge_command_is_shared(hive):
    from beadhive import worktree_merge

    cmd = worktree_merge.merge_command(
        "/x", "b", name="n", email="e", signing_key="~/k", sign=True, message="m"
    )
    assert cmd[:5] == ["git", "-C", "/x", "-c", "rerere.enabled=false"]
    assert cmd[-5:] == ["merge", "--no-ff", "-m", "m", "b"]
    assert "commit.gpgsign=true" in cmd and "user.name=n" in cmd and "user.email=e" in cmd


@pytest.fixture(autouse=True)
def _merge_dates(monkeypatch):
    """Every ``--no-ff`` merge is stamped with a fixed date (the product scrubs ambient ``GIT_*``
    from its git calls, so the stamp is injected at the ``worktree.run`` seam).  Same-second
    merges of the same inputs are the same commit (same identity, parents, tree and message), so
    each merge gets its own second: M (scratch) and today's merge_no_ff then always differ, and
    the tests that mean "a different commit" never race the wall clock (bh-b0nm4d)."""
    real, ticks = worktree.run, itertools.count()

    def run(args, **kw):
        if "--no-ff" in args:
            when = f"@{1_700_000_000 + next(ticks)} +0000"
            kw["env"] = {
                **(kw.get("env") or {}),
                "GIT_AUTHOR_DATE": when,
                "GIT_COMMITTER_DATE": when,
            }
        return real(args, **kw)

    monkeypatch.setattr(worktree, "run", run)
