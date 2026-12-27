"""An open gate on an epic stops its land, as it does a bead's merge (bh-6strrt).

The gates bd cannot wire to an epic with a blocks edge are still its gates: they name it in
their description, which is how every gate is matched to a bead.
"""

from __future__ import annotations

import pytest
import typer

from beadhive import work
from test_work import (
    CONFIG_YAML_PR,
    _git,
    _land_two_bead_molecule,
    _minted_host_identity,
    fakebd,
    fakegh,
    hive,
)

__all__ = ["_minted_host_identity", "fakebd", "fakegh", "hive"]

EPIC = "mr-1"
BRANCH = f"wt/bead/epic/{EPIC}"


def _molecule(hive, fakebd):
    _land_two_bead_molecule(hive, fakebd)
    fakebd.beads[EPIC]["issue_type"] = "epic"


def _gate(fakebd, bead, reason="security: scan", **values):
    gate = {"id": f"x{len(fakebd.gates)}", "status": "open"}
    gate |= {"description": f"Ad-hoc gate blocking {bead}\n\nReason: {reason}"} | values
    fakebd.gates.append(gate)
    return gate


def _finish():
    work.finish(epic=EPIC, hive="myrepo")


def _merge_molecule():
    work.merge(bead=EPIC, group="", hive="myrepo", rm=False, molecule=True)


def _main(hive):
    return _git("rev-parse", "main", cwd=hive.main).stdout


def _land_by_hand(hive):
    """Put the container on main without bh, as a merged PR or a crashed finish leaves it."""
    _git("checkout", "-q", "main", cwd=hive.main)
    _git("merge", "-q", "--no-ff", BRANCH, "-m", f"chore(merge): molecule {EPIC}", cwd=hive.main)


def _runs(monkeypatch, then=lambda: None):
    """Record each molecule validation, running ``then`` while it does."""
    runs = []
    validate = work._validate_molecule_checkout

    def validating(*args, **kwargs):
        runs.append(args)
        then()
        return validate(*args, **kwargs)

    monkeypatch.setattr(work, "_validate_molecule_checkout", validating)
    return runs


def _refused(capsys, hive, fakebd, run):
    before = _main(hive)
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        run()
    assert _main(hive) == before
    assert fakebd.beads[EPIC]["status"] != "closed"
    assert _git("rev-parse", "--verify", BRANCH, cwd=hive.main).returncode == 0
    return capsys.readouterr().err


def _lands(fakebd, run):
    run()
    assert fakebd.beads[EPIC]["status"] == "closed"


@pytest.mark.parametrize("review", ["human", "gh:pr"])
@pytest.mark.parametrize("run", [_finish, _merge_molecule], ids=["finish", "merge-molecule"])
def test_an_open_security_gate_on_the_epic_refuses_the_land_before_validation(
    hive, fakebd, capsys, monkeypatch, run, review
):
    _molecule(hive, fakebd)
    gate = _gate(fakebd, EPIC)
    text = hive.cfg_path.read_text()
    hive.cfg_path.write_text(text.replace('review_gate: "human"', f'review_gate: "{review}"'))
    runs = _runs(monkeypatch)

    err = _refused(capsys, hive, fakebd, run)

    assert f"security gate {gate['id']}: needs a warden" in err and "--as warden/" in err, err
    assert not runs


def test_a_resolved_security_gate_lets_the_epic_land(hive, fakebd):
    _molecule(hive, fakebd)
    _gate(fakebd, EPIC, status="closed", close_reason="approved by warden/w")

    _lands(fakebd, _finish)


def test_a_gate_opened_during_validation_refuses_the_land(hive, fakebd, capsys, monkeypatch):
    _molecule(hive, fakebd)
    runs = _runs(monkeypatch, lambda: _gate(fakebd, EPIC))

    err = _refused(capsys, hive, fakebd, _finish)

    assert "security gate" in err and runs


@pytest.mark.parametrize(
    "bead, reason, says",
    [
        (f"{EPIC}.1", f"kickoff {EPIC}", f"bh plan approve {EPIC}"),
        (f"{EPIC}.1", f"release-hold: {EPIC} — held", "--as releaser/"),
        (EPIC, "bh:review abc1234", f"bh work approve {EPIC}"),
        (EPIC, "intake-hold: report", "only the intake module"),
        (EPIC, "operator hold", "bh bd gate resolve"),
        (EPIC, "pr-merge #7", "bh bd gate resolve"),  # nothing lands by PR here
    ],
    ids=["kickoff", "release-hold", "review", "intake-hold", "ad-hoc", "stray-pr-merge"],
)
def test_each_open_gate_that_names_the_epic_refuses_and_says_who_clears_it(
    hive, fakebd, capsys, bead, reason, says
):
    _molecule(hive, fakebd)
    gate = _gate(fakebd, bead, reason)

    err = _refused(capsys, hive, fakebd, _finish)

    assert gate["id"] in err and says in err, err


@pytest.mark.parametrize(
    "reason",
    ["[security: scan]", " security: scan", "Security scan pending", "audit of SECURITY first"],
)
def test_a_gate_that_means_security_is_never_offered_gate_resolve(hive, fakebd, capsys, reason):
    _molecule(hive, fakebd)
    gate = _gate(fakebd, EPIC, reason)

    err = _refused(capsys, hive, fakebd, _finish)

    (line,) = [line for line in err.splitlines() if gate["id"] in line]
    assert "gate resolve" not in line, line
    assert "warden" in line, line


def test_a_gate_of_another_bead_or_a_nested_epic_does_not_hold_the_epic(hive, fakebd):
    _molecule(hive, fakebd)
    _gate(fakebd, f"{EPIC}.1")
    _gate(fakebd, f"{EPIC}.3.1", f"kickoff {EPIC}.3")
    _gate(fakebd, "mr-10")

    _lands(fakebd, _finish)


def test_a_rerun_after_a_red_validation_lands(hive, fakebd, monkeypatch):
    _molecule(hive, fakebd)
    validate = work._validate_molecule_checkout

    def red(*_args, **_kwargs):
        raise typer.Exit(1)

    monkeypatch.setattr(work, "_validate_molecule_checkout", red)
    with pytest.raises(typer.Exit):
        _finish()
    monkeypatch.setattr(work, "_validate_molecule_checkout", validate)

    _lands(fakebd, _finish)


def test_a_pr_landing_reruns_past_its_own_gate_and_stops_at_another(hive, fakebd, fakegh, capsys):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _molecule(hive, fakebd)
    _finish()
    fakegh.prs = [{"number": 7, "url": fakegh.create_url, "state": "OPEN", "mergedAt": None}]
    assert any("pr-merge" in g["description"] and g["status"] == "open" for g in fakebd.gates)

    _finish()  # its own landing gate is open by design

    _gate(fakebd, EPIC)
    assert "security gate" in _refused(capsys, hive, fakebd, _finish)


OWN_REASON = "pr-merge PR #7 https://github.com/o/r/pull/7"


@pytest.mark.parametrize(
    "reason, values",
    [
        ("security: pr-merge token", {"await_type": "human"}),
        ("security: pr-merge token", {"await_type": "gh:pr"}),
        (OWN_REASON, {"await_type": "human"}),
        (f"{OWN_REASON} security: leaked key", {"await_type": "gh:pr"}),
        (f"{OWN_REASON}\nsecurity: leaked key", {"await_type": "gh:pr"}),
        ("pr-merge hold until the audit is done", {"await_type": "gh:pr"}),
    ],
    ids=["security", "security-gh", "own-text-human", "own-text-more", "own-text-2nd", "word"],
)
def test_only_bhs_own_pr_merge_gate_is_passed_by_a_pr_rerun(
    hive, fakebd, fakegh, capsys, reason, values
):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _molecule(hive, fakebd)
    gate = _gate(fakebd, EPIC, reason, **values)

    err = _refused(capsys, hive, fakebd, _finish)

    assert gate["id"] in err and not fakegh.created(), err


@pytest.mark.parametrize(
    "reason", [OWN_REASON, "pr-merge PR #7", "pr-merge PR https://x/pull/7", "pr-merge PR"]
)
def test_every_form_bh_ever_wrote_for_its_own_gate_is_passed(reason):
    """`pr-merge` + `_pr_ref(pr)`, unchanged since PR landing exists."""
    gate = {"await_type": "gh:pr", "description": f"Ad-hoc gate blocking x\n\nReason: {reason}"}

    assert work.work_logic.is_own_pr_merge_gate(gate)


def test_work_land_resolves_its_own_gate_and_names_the_ones_still_open(
    hive, fakebd, fakegh, capsys
):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _molecule(hive, fakebd)
    _finish()
    fakegh.prs = [
        {"number": 7, "url": fakegh.create_url, "state": "MERGED", "mergedAt": "2026-01-01"}
    ]
    other = _gate(fakebd, EPIC, "security: pr-merge token", await_type="human")
    capsys.readouterr()

    work.land(bead=EPIC, hive="myrepo")

    err = capsys.readouterr().err
    assert other["status"] == "open" and f"{other['id']} (security:" in err, err
    assert [g["status"] for g in fakebd.gates if OWN_REASON[:8] in g["description"]] == [
        "closed",
        "open",
    ]
    assert fakebd.beads[EPIC]["status"] == "closed"


def test_a_gate_opened_during_validation_opens_no_pr(hive, fakebd, fakegh, capsys, monkeypatch):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _molecule(hive, fakebd)
    checkout = work.worktree.clean_checkout

    def validating(*args, **kwargs):
        _gate(fakebd, EPIC)
        return checkout(*args, **kwargs)

    monkeypatch.setattr(work.worktree, "clean_checkout", validating)

    assert "security gate" in _refused(capsys, hive, fakebd, _finish)
    assert not fakegh.created()


def test_a_gate_on_a_child_that_names_the_epic_in_its_text_refuses(hive, fakebd, capsys):
    """Gates are matched by what they say, as for a bead's merge: the mention is enough."""
    _molecule(hive, fakebd)
    gate = _gate(fakebd, f"{EPIC}.1", f"security: key in {EPIC}")

    err = _refused(capsys, hive, fakebd, _finish)

    assert f"security gate {gate['id']}" in err, err


def test_an_epic_already_on_main_is_closed_whatever_gate_is_open(hive, fakebd, capsys):
    """Nothing is left to hold back: the re-run only closes, as for a bead already landed."""
    _molecule(hive, fakebd)
    _land_by_hand(hive)
    gate = _gate(fakebd, EPIC)
    capsys.readouterr()

    _lands(fakebd, _finish)

    named = [line for line in capsys.readouterr().err.splitlines() if gate["id"] in line]
    assert len(named) == 1 and "closed with open gate(s)" in named[0], named


def test_a_finish_after_the_landing_pr_was_merged_closes_the_epic(hive, fakebd, fakegh):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    _molecule(hive, fakebd)
    _finish()
    _land_by_hand(hive)
    assert any("pr-merge" in g["description"] and g["status"] == "open" for g in fakebd.gates)

    _lands(fakebd, _finish)


@pytest.mark.parametrize("answered", [True, False], ids=["query", "no-query"])
def test_a_land_with_no_gate_looks_twice_and_never_lists_every_gate_when_the_query_answers(
    hive, fakebd, monkeypatch, answered
):
    """One lookup before validation, one before the landing commit."""
    _molecule(hive, fakebd)
    reads = []
    routes = work.bd_cli.routes

    def counted(cwd):
        real = routes(cwd)
        naming = real.gates_naming

        def gates_naming(bead, **kwargs):
            if bead == EPIC:
                reads.append(kwargs["include_resolved"])
                if answered:
                    return [g for g in fakebd.gates if kwargs["include_resolved"]]
            return naming(bead, **kwargs)

        real.gates_naming = gates_naming
        return real

    monkeypatch.setattr(work.bd_cli, "routes", counted)

    _lands(fakebd, _finish)

    assert reads == [True, False]
