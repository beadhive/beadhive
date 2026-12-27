"""Real bd: the command a landing refusal names for a gate clears it (bh-sf9o8t)."""

from __future__ import annotations

import re
import shlex

import pytest
import typer

from beadhive import work, work_intake
from harness.beads import bd, skip_if_no_bd, status
from harness.hive import server_hives
from harness.world import git

pytestmark = [pytest.mark.integration, skip_if_no_bd]


@pytest.fixture
def hive(world, tmp_path_factory, tmp_path):
    with server_hives(world, tmp_path_factory, tmp_path) as build:
        yield build()


def _new(hive, kind: str = "task") -> str:
    args = ("create", "a change", "--type", kind, "--silent")
    return bd(*args, cwd=hive.main, capture=True).stdout.strip().splitlines()[-1]


def _gate(hive, bead: str, reason: str) -> None:
    bd("gate", "create", "--blocks", bead, "--reason", reason, cwd=hive.main, check=False)


def _lines(hive, bead: str) -> list[str]:
    return work.work_logic.open_gate_lines(bead, hive.main)


def _named(line: str) -> list[str]:
    """The last command a refusal line names, without its environment and ``bh``."""
    command = shlex.split(re.findall("`([^`]+)`", line)[-1])
    return command[command.index("bh") + 1 :]


@pytest.mark.parametrize("kind", ["task", "epic"])
@pytest.mark.parametrize(
    "reason", ["an operator hold", "pr-merge hold until the audit is done", "kickoff, unnamed"]
)
def test_the_named_command_resolves_an_ad_hoc_gate(hive, kind, reason):
    bead = _new(hive, kind)
    _gate(hive, bead, reason)
    (line,) = _lines(hive, bead)

    command = _named(line)
    assert command[:3] == ["bd", "gate", "resolve"]
    bd(*command[1:], cwd=hive.main)

    assert _lines(hive, bead) == []


@pytest.mark.parametrize("marker, seat", [("security:", "warden"), ("release-hold:", "releaser")])
def test_the_named_seat_clears_each_of_two_gates(hive, marker, seat):
    """The newer gate is cleared first; the older one must still be clearable after it."""
    bead = _new(hive)
    for round_ in ("first", "second"):
        _gate(hive, bead, f"{marker} {round_}")

    for left in (1, 0):
        assert f"--as {seat}/<name>" in _lines(hive, bead)[0]
        work.approve(bead=bead, as_=f"{seat}/w", hive=hive.repo)
        assert len(_lines(hive, bead)) == left


def test_the_named_command_lifts_an_intake_hold(hive):
    report = _new(hive)
    bd("update", report, "--add-label", "intake:untriaged", cwd=hive.main)
    _gate(hive, report, "intake-hold: external report, never work")
    (line,) = _lines(hive, report)

    command = _named(line)
    assert command[:3] == ["work", "reject", report]
    work_intake.reject(bead=report, reason="not wanted", as_="dev/me", hive=hive.repo)

    assert status(hive.main, report)["status"] == "closed"
    assert _lines(hive, report) == []


@pytest.mark.parametrize("blocks", ["the-epic", "another-bead"])
def test_a_landed_epic_with_an_open_gate_says_so(hive, capsys, blocks):
    """A gate that blocks the epic keeps it open, and bh says why; one that only names it lets it
    close, and bh names the gate."""
    epic = _new(hive, "epic")
    branch = f"wt/bead/epic/{epic}"
    git("checkout", "-qb", branch, cwd=hive.main)
    (hive.main / "f.txt").write_text("x")
    git("add", "-A", cwd=hive.main)
    git("commit", "-qm", "feat: f", cwd=hive.main)
    git("checkout", "-q", "main", cwd=hive.main)
    git("merge", "-q", "--no-ff", branch, "-m", f"chore(merge): molecule {epic}", cwd=hive.main)
    blocked = epic if blocks == "the-epic" else _new(hive)
    _gate(hive, blocked, f"security: pr-merge token in {epic}")
    (gate,) = [g for g in work.work_logic.read_bead_gates(epic, hive.main)]
    capsys.readouterr()

    try:
        work.finish(epic=epic, hive=hive.repo)
    except typer.Exit as exc:  # pragma: no cover - the assertion below shows why
        pytest.fail(f"exit {exc.exit_code}: {capsys.readouterr().err}")

    seen = capsys.readouterr()
    named = [line for line in (seen.out + seen.err).splitlines() if gate["id"] in line]
    assert len(named) == 1, seen
    if blocks == "the-epic":
        assert "KEPT OPEN" in named[0] and status(hive.main, epic)["status"] != "closed"
    else:
        assert "closed with open gate(s)" in named[0] and "security: pr-merge" in named[0]
        assert status(hive.main, epic)["status"] == "closed"
