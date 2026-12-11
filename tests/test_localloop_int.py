"""Integration: the `local` tier against a REAL `bd` binary (bh-c6dk.5).

The properties here are the ones a faked `bd` cannot prove, and they are the ones the bead calls
out as acceptance:

* **RESTART IS THE DURABILITY EVENT.** Kill a loop mid-molecule, start another against the same
  hive, and assert no bead is double-claimed, no seat is left spending, and the molecule still
  completes. The bead is explicit that this must be TESTED, not assumed, because the original
  filing never mentioned surviving a restart at all.
* **An open `type:human` gate holds its bead back.** `bd gate check` resolves timer/gh/bead gates
  and never a human one, so the bead never becomes ready — proven against real gate semantics
  rather than a mock that returns whatever the test wanted.
* **The normal cancellation path releases the claim immediately**, without waiting out the
  5-minute lease TTL that `bd reclaim` (the backstop) depends on.

Marked `integration` + self-skips without `bd` on PATH, per this repo's marker convention.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from beadhive import beads_routing, dispatch_state, localloop
from beadhive.run import run
from beadhive.state import CAUSE_RUN_BLOCKED, CAUSE_RUN_CANCELLED, DISPATCH_DIM
from harness.beads import bd, bd_json, skip_if_no_bd
from harness.readiness import ReadyFifo
from harness.server_store import init_server, server_template, stores

pytestmark = [pytest.mark.integration, skip_if_no_bd]

#: Built from `beadhive.state`, never spelled out (bh-4kq1b, mirroring what bh-bwcxx did to
#: `scripts/demo_local_loop.py`). These three assertions carried the PRE-rename literals
#: `dispatch:cancelled` / `dispatch:blocked` for as long as it took someone to run the suite by
#: hand — a rename inside the package cannot desync a label the test derives from the constant.
DISPATCH_CANCELLED_LABEL = f"{DISPATCH_DIM}:{CAUSE_RUN_CANCELLED}"
DISPATCH_BLOCKED_LABEL = f"{DISPATCH_DIM}:{CAUSE_RUN_BLOCKED}"

STUB_SEAT = Path(__file__).parent / "fixtures" / "stub_seat.py"


@pytest.fixture(autouse=True)
def _bd_cli_fallback_route(monkeypatch):
    """These hives are unregistered stores the product cannot resolve a Beads service for: opt
    into the bd CLI route exactly as a hive would with ``work.beads.route: api+cli-fallback``
    (bh-m36pc); the default ``api`` route fails closed. ``make_hive`` hands the dispatch reads the
    store's own service through the session seam instead (bh-9u3pu8)."""
    monkeypatch.setattr(
        beads_routing, "configured_route", lambda *_a, **_k: beads_routing.ROUTE_API_CLI_FALLBACK
    )


def async_test(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


# ---- a real scratch hive ----------------------------------------------------------------------


#: Every scratch hive is a copy of ONE run-wide template (bh-9u3pu8): the bead ids differ per
#: test only by store, never by prefix, and no assertion here depends on a prefix.
_PREFIX = "ll"


def _build_hive(path: Path) -> None:
    """A real git clone + a real server-mode `bd` store (``bd init --server``), with a root commit.

    The commit is not decoration: `git worktree add` needs something to fork from, and
    :func:`_worktree` below provisions one PER BEAD because the loop refuses to spawn a
    `developer` seat whose workspace is the main clone (see `_claimer`).
    """
    run(["git", "init", "-q", "-b", "main"], cwd=str(path), check=True, capture=True)
    for key, value in (("user.name", "int test"), ("user.email", "int@example.invalid")):
        run(["git", "config", key, value], cwd=str(path), check=True, capture=True)
    run(
        ["git", "commit", "-q", "--allow-empty", "-m", "root"],
        cwd=str(path),
        check=True,
        capture=True,
    )
    init_server(path, _PREFIX)


@pytest.fixture
def make_hive(tmp_path_factory, tmp_path: Path, monkeypatch) -> Iterator[Callable[..., Path]]:
    """``make_hive(path, api=True)``: a fresh copy of the sealed template at ``path``, with its own
    ``dolt sql-server`` (stopped by pid at teardown).

    The loop's ``bd`` calls inherit the test's environment, so its sandbox port is pinned to the
    store's own server. With ``api`` the loop's dispatch reads (molecule progress, swarm members,
    the ready poll, event rows, local-loop state) take the Beads API route over the store's own
    disposable ``bd serve``, through the product's session seam
    (``dispatch_state.session_factory``); without it they take the CLI-compatibility route of the
    local no-server tier."""
    template = server_template(tmp_path_factory, "localloop-hive", _build_hive)
    with stores(tmp_path) as held:

        def make(path: Path, *, api: bool = True) -> Path:
            store = held.copy_to(template, path)
            store.pin_ambient_port(monkeypatch)
            if api:
                monkeypatch.setattr(dispatch_state, "session_factory", store.session_factory())
            return store.path

        yield make


def _worktree(main: Path, bead: str) -> str:
    """Provision the bead's OWN managed worktree, the way `bh work next` does in production.

    Sibling to the clone (`<tmp>/worktrees/<id>`, off `wt/bead/issue/<id>`) so it mirrors the
    real `$BH_WORKTREES` layout and never lands inside the hive dir, where it would be picked up
    as untracked content of the integration branch.
    """
    target = main.parent / "worktrees" / bead
    if not target.is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        run(
            ["git", "worktree", "add", "-q", "-b", f"wt/bead/issue/{bead}", str(target), "main"],
            cwd=str(main),
            check=True,
            capture=True,
        )
    return str(target)


def _created(res) -> str:
    for line in (res.stdout or "").splitlines():
        if "Created issue:" in line:
            return line.split("Created issue:", 1)[1].strip().split()[0]
    raise AssertionError(f"no bead id in: {res.stdout!r}")


def _seed(main: Path, titles) -> tuple[str, list[str]]:
    epic = _created(bd("create", "molecule", "-t", "epic", "-p", "1", cwd=main, capture=True))
    ids = [
        _created(bd("create", t, "-t", "task", "-p", "2", "--parent", epic, cwd=main, capture=True))
        for t in titles
    ]
    bd("update", epic, "--status", "in_progress", cwd=main, capture=True)
    return epic, ids


def _row(bead: str, main: Path) -> dict:
    data = bd_json("show", bead, cwd=main)
    if isinstance(data, list):
        data = data[0] if data else None
    return data if isinstance(data, dict) else {}


def _brief(main: Path, bead: str, text: str) -> str:
    """A stub-seat brief, written where `_default_instructions` writes the real one.

    `.beads/dispatch/` UNDER THE HIVE DIR, not some sibling scratch dir, and that placement is
    load-bearing (bh-4kq1b): `find_orphan_seats` scopes discovery to a path every seat of THIS
    hive carries in its argv, and the loop passes `hive_dir`. Once the workspace is a real
    per-bead worktree (as it is in production, and now here), `--instructions` is the ONLY
    argument still under the hive dir — a brief written elsewhere narrows the seat out of
    discovery and the restart test's reap silently finds nothing.
    """
    path = main / ".beads" / "dispatch" / f"{bead}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")
    return str(path)


def _claimer(main: Path, actor: str):
    """A minimal real-`bd` stand-in for `bh work next`.

    Deliberately NOT the real verb here: `bh work next` also resolves the worktree through the
    full config/registry path, which is `tests/test_work_next.py`'s subject and would drown these
    tests in setup. The property under test is what BEADS does across a restart, so the claim is a
    real `bd update --claim` against a real store — the race semantics `bh work next` wraps are
    already covered where they live.

    WHAT IT MUST NOT SHORTCUT (bh-4kq1b): the *provisioning* half. This returned
    `worktree=str(main)` — the MAIN CLONE — which `bh-e7r9q`'s `_workspace_permitted` correctly
    began refusing, because a `developer` seat there would commit onto the integration branch.
    Every claim then dead-ended in `dispatch:provisioning_failed` and four load-bearing tests
    went red for a reason that had nothing to do with what they assert. `bh work next` hands back
    a per-bead worktree, so the stand-in does too.
    """

    def claim() -> localloop.ClaimResult:
        rows = bd_json("ready", cwd=main) or []
        for row in rows:
            bead = str(row.get("id") or "")
            if not bead or str(row.get("issue_type") or "") in ("epic", "gate", "event"):
                continue
            bd("update", bead, "--claim", cwd=main, actor=actor, capture=True)
            fresh = _row(bead, main)
            if str(fresh.get("assignee") or "") == actor:
                return localloop.ClaimResult(
                    claimed=bead, worktree=_worktree(main, bead), actor=actor
                )
        return localloop.ClaimResult(reason="none_eligible")

    return claim


def _seats(loop) -> tuple:
    """The live processes behind the loop's in-flight entries. The loop holds only runtime
    handles (bh-03rvd); the default LocalRuntime holds the processes."""
    return tuple(loop.runtime._runs[bead] for bead in loop.in_flight)


def _loop(main: Path, epic: str, *, actor="dev/int", briefs=None, **kw):
    briefs = briefs or {}
    kw.setdefault("caps", localloop.Caps(max_concurrency=1))
    return localloop.LocalLoop(
        hive_dir=main,
        epic=epic,
        actor=actor,
        seat_command=f"{sys.executable} {STUB_SEAT}",
        poll_interval=0.1,
        envelope_grace=5.0,
        terminate_grace=5.0,
        claim=_claimer(main, actor),
        instructions=lambda _a, bead, _r: _brief(main, bead, briefs.get(bead, "STUB_STATUS=done")),
        **kw,
    )


# ---- an open human gate is not dispatchable ------------------------------------------------


@async_test
async def test_an_open_human_gate_keeps_its_bead_out_of_the_ready_set(tmp_path, make_hive):
    """`bd gate check` runs at the head of every pass and never resolves a human gate, so the
    bead behind it is never ready and never spawned. The runtime cannot advance a decision a
    person owes — and the person needs no runtime running to give it."""
    main = make_hive(tmp_path / "hive")
    epic, (gated,) = _seed(main, ["behind a human gate"])
    bd(
        "gate",
        "create",
        "--blocks",
        gated,
        "--type",
        "human",
        "--reason",
        "needs a person",
        cwd=main,
        capture=True,
    )

    loop = _loop(main, epic)
    for _ in range(3):
        report = await loop.run_pass()
        assert gated not in report.dispatched
    assert _row(gated, main)["status"] == "open", "the gated bead must never have been claimed"
    await loop.shutdown()

    # Resolve it the way a human does — no runtime involved — and it becomes ordinary work.
    gates = [
        g
        for g in (bd_json("list", "--include-gates", "--all", cwd=main) or [])
        if str(g.get("issue_type") or "") == "gate"
    ]
    assert gates, "the gate itself must exist as a bead"
    bd("gate", "resolve", str(gates[0]["id"]), "--reason", "approved", cwd=main, capture=True)

    loop2 = _loop(main, epic)
    report = await loop2.run_pass()
    assert report.dispatched == (gated,)
    await loop2.shutdown()


# ---- restart is the durability event ----------------------------------------------------------


@async_test
async def test_restart_mid_molecule_neither_double_claims_nor_leaves_a_seat_spending(
    tmp_path, make_hive
):
    """The headline durability property, driven end to end.

    Loop A claims a bead and spawns a (hanging) seat, then DISAPPEARS the way a `kill -9` leaves
    it: no shutdown, no cancel, the in-flight map simply gone and the seat still running. Loop B
    starts against the same hive and must (1) not claim that bead a second time, (2) reap the
    orphaned seat rather than leave it spending, and (3) still drive the molecule to completion.
    """
    main = make_hive(tmp_path / "hive")
    epic, (first, second) = _seed(main, ["the one in flight when the loop dies", "the next one"])

    loop_a = _loop(main, epic, briefs={first: "STUB_HANG=true"})
    report = await loop_a.run_pass()
    assert len(report.dispatched) == 1
    claimed = report.dispatched[0]
    orphan = _seats(loop_a)[0]
    orphan_pgid = orphan.pgid
    assert _row(claimed, main)["status"] == "in_progress"

    # kill -9 of the LOOP: its own state evaporates, the seat it spawned does not (that is the
    # whole point of start_new_session — the seat has its own session and survives its parent).
    # The runtime forgets the seat too. Its private event-loop thread keeps running only as
    # this test process's child reaper — in a real kill -9 that is init's job, and a stopped
    # loop here would leave the reaped orphan as an unreaped zombie still counted in its group.
    dead_runtime = loop_a.runtime
    loop_a.in_flight.clear()
    dead_runtime._runs.clear()
    del loop_a
    assert localloop.group_alive(orphan_pgid), "the seat must outlive the loop, as it would"

    loop_b = _loop(main, epic, briefs={first: "STUB_STATUS=done", second: "STUB_STATUS=done"})
    restart = await loop_b.run_pass()

    # (2) reaped, not adopted, not left spending
    assert claimed in restart.orphans_reaped
    assert not localloop.group_alive(orphan_pgid)
    # (1) no double claim: the bead this loop dispatched is never the orphaned one still held by
    # a dead worker — the orphan's claim was released first, so any re-dispatch is a FRESH turn.
    assert len(set(restart.dispatched)) == len(restart.dispatched)
    assert all(_row(b, main).get("assignee") == "dev/int" for b in restart.dispatched)
    # (3) the molecule still completes
    for _ in range(12):
        seats = _seats(loop_b)
        if seats:
            exited = await asyncio.gather(*(seat.wait_exit(timeout=5.0) for seat in seats))
            assert all(exited), "the replacement seats should finish within the bounded wait"
        pass_report = await loop_b.run_pass()
        for bead, outcome in pass_report.harvested:
            if outcome == "done":
                bd("close", bead, "--reason", "seat done", cwd=main, actor="dev/int", capture=True)
        if pass_report.decision and pass_report.decision.row in ("finish", "done"):
            break
    await loop_b.shutdown()
    dead_runtime.close()  # nothing left in its run map: this only joins the reaper thread
    rows = bd_json("list", "--id", f"{first},{second},{claimed}", "--all", cwd=main) or []
    by_id = {row["id"]: row for row in rows}
    assert {by_id[bead]["status"] for bead in (first, second)} == {"closed"}, by_id
    labels = by_id[claimed].get("labels") or []
    assert DISPATCH_CANCELLED_LABEL in labels, "the restart must be legible in the beads afterwards"


@async_test
async def test_a_fresh_loop_re_derives_the_same_world_from_bd(tmp_path, make_hive):
    """Restart is a no-op *by construction*: two loops that never met must see the same molecule,
    because the whole decision input comes from `bd` and nothing is cached or persisted.

    On the CLI-compatibility route (the local no-server tier, which must keep working): the other
    loop tests read over the Beads API."""
    main = make_hive(tmp_path / "hive", api=False)
    epic, ids = _seed(main, ["one", "two", "three"])
    bd("close", ids[0], "--reason", "already done", cwd=main, capture=True)

    first = _loop(main, epic).load_molecule(budget=2)
    second = _loop(main, epic).load_molecule(budget=2)
    assert [b.get("id") for b in first.beads] == [b.get("id") for b in second.beads]
    assert first.epic_status == second.epic_status
    assert {b.get("id") for b in first.beads} == set(ids)


# ---- claim release is the normal path; reclaim is the backstop --------------------------------


@async_test
async def test_cancelling_releases_the_claim_without_waiting_out_the_lease_ttl(tmp_path, make_hive):
    """The lease TTL is 5 minutes and `bd reclaim` is the only recovery for a holder that DIED.
    A run this loop stopped on purpose must be re-dispatchable on the very next pass instead."""
    main = make_hive(tmp_path / "hive")
    epic, (bead,) = _seed(main, ["a hanging seat"])

    loop = _loop(main, epic, briefs={bead: "STUB_HANG=true"})
    await loop.run_pass()
    assert _row(bead, main)["status"] == "in_progress"
    started = time.monotonic()

    await loop.shutdown()

    assert time.monotonic() - started < 60, "cancellation must not wait out any TTL"
    row = _row(bead, main)
    assert row["status"] == "open"
    assert not row.get("assignee")
    assert DISPATCH_CANCELLED_LABEL in (row.get("labels") or [])


@async_test
async def test_a_failure_cause_is_a_real_event_bead_and_a_label(tmp_path, make_hive):
    """`bd set-state` atomically writes BOTH: an event bead (the source of truth, from which
    retry counts are DERIVED) and a `dispatch:<value>` label (the fast-lookup cache). Asserted
    against real bd because the two-writes-in-one behavior is bd's, not ours."""
    main = make_hive(tmp_path / "hive")
    epic, (bead,) = _seed(main, ["a bead the seat reports blocked"])

    loop = _loop(main, epic, briefs={bead: "STUB_STATUS=blocked"})
    await loop.run_pass()
    for seat in _seats(loop):
        assert await seat.wait_exit(60), "the seat never exited"
    report = await loop.run_pass()
    assert report.harvested, "the exited seat was not harvested by the next pass"
    await loop.shutdown()

    assert DISPATCH_BLOCKED_LABEL in (_row(bead, main).get("labels") or [])
    # `--all`: event beads are created CLOSED, so a default `bd list` would show none of them —
    # which is exactly what would make a DERIVED retry count silently read zero forever.
    events = [
        e
        for e in (bd_json("list", "--parent", bead, "--include-infra", "--all", cwd=main) or [])
        if str(e.get("issue_type") or "") == "event"
    ]
    assert events, "the cause must exist as an event bead, not only as a label"
    assert any("dispatch" in json.dumps(e).lower() for e in events)


# ---- dry-run: decide-only over a real hive proves zero mutation (bh-3xl60) --------------------


def _snapshot(main: Path) -> list[dict]:
    """Every bead in the hive (including infra/gates/events), sorted by id — the byte-identical
    comparison a dry pass has to pass. Against a REAL `bd`, not a fake, because "nothing was
    written" is exactly the property a mocked `bd` cannot prove."""
    rows = bd_json("list", "--include-infra", "--include-gates", "--all", cwd=main) or []
    return sorted(rows, key=lambda r: str(r.get("id") or ""))


@async_test
async def test_a_dry_pass_over_a_seeded_hive_mutates_nothing(tmp_path, make_hive):
    """THE HARD REQUIREMENT. A decide-only pass over a seeded scratch hive produces a REAL
    decision (a bead really would be dispatched) and provably changes NOTHING — bead count and
    every bead's full state byte-identical before and after, not just "no exception"."""
    main = make_hive(tmp_path / "hive")
    epic, (bead,) = _seed(main, ["would be dispatched"])

    before = _snapshot(main)
    loop = _loop(main, epic, dry_run=True)
    report = await loop.run_pass()

    assert report.dry_run is True, "LOUD on the record itself"
    assert report.decision.action == "dispatch", "a real decision — this bead WOULD dispatch"
    assert report.decision.beads == (bead,)
    assert report.dispatched == (), "but nothing was actually dispatched"
    assert loop.in_flight == {}

    after = _snapshot(main)
    assert len(after) == len(before), "bead COUNT must be byte-identical"
    assert after == before, "every bead's full STATE must be byte-identical, not just its count"
    row = _row(bead, main)
    assert row["status"] == "open"
    assert not row.get("assignee")


@async_test
async def test_a_dry_pass_proves_the_never_act_guard_rather_than_assuming_it(tmp_path, make_hive):
    """Deliberately make a dry pass attempt a write, and confirm the guard actually catches it
    (bh-bwcxx's lesson: a guard nobody has watched fail is not evidence). `_act` is the ONE call
    site that claims/provisions/spawns/writes; invoking it directly against a `dry_run=True`
    loop — bypassing `run_pass`'s own control flow entirely — must raise rather than silently
    landing the write, and the hive must be provably untouched afterward."""
    from beadhive import work_next

    main = make_hive(tmp_path / "hive")
    epic, (bead,) = _seed(main, ["would be dispatched"])
    before = _snapshot(main)

    loop = _loop(main, epic, dry_run=True)
    verdict = work_next.decide(loop.load_molecule(budget=1))
    assert verdict.action == "dispatch" and verdict.beads == (bead,), "a real write WOULD land"

    report = localloop.PassReport(dry_run=True)
    with pytest.raises(RuntimeError, match="dry-run"):
        await loop._act(verdict, report, room=1)

    assert _snapshot(main) == before, "the guard must fire BEFORE any write reaches bd"


# ---- orphan discovery is specific -------------------------------------------------------------


def test_orphan_discovery_never_matches_an_unrelated_process():
    """Discovery keys on a `--bead <id>` match, the contract's `--session_id` marker, AND the
    hive scope. Anything looser reaps other people's processes: bead ids are unique only within
    a hive, so without the scope a second hive (or a second loop) reusing an id loses a live
    seat. That is not hypothetical — it happened between two test workers on one machine."""
    ps = "\n".join(
        [
            "  111   111 /usr/bin/vim notes-about-rs-1.md",
            "  222   222 grep -r rs-1 .",
            "  333   333 py stub_seat.py --workspace /hives/a --bead rs-1 --session_id abc",
            "  444   444 py stub_seat.py --workspace /hives/b --bead rs-1 --session_id def",
            f"{os.getpid():>5} {os.getpgid(0):>5} pytest --workspace /hives/a --bead rs-1 "
            "--session_id self",
        ]
    )
    found = localloop.find_orphan_seats(["rs-1"], scope="/hives/a", ps_output=ps)
    assert [pid for pid, _pgid, _argv in found] == [333], "the other hive's seat is not ours"


def test_orphan_discovery_is_a_noop_without_beads():
    assert localloop.find_orphan_seats([]) == ()


def test_a_reaped_orphan_is_reported_and_not_silently_dropped(tmp_path):
    """`ps` is the discovery source; the reap itself is proven in the restart test above. This
    guards the narrower promise that a scan failure degrades to "found nothing" rather than
    crashing a pass."""
    completed = subprocess.run(["ps", "-eo", "pid=,pgid=,args="], capture_output=True, text=True)
    assert completed.returncode == 0, "the demo/loop relies on ps being available"
    assert localloop.find_orphan_seats(["definitely-not-a-bead-id"], scope="/nowhere") == ()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ps")
def test_a_real_seat_is_found_through_real_ps_on_a_narrow_terminal(tmp_path, monkeypatch):
    """THE positive arm, and the one the suite did not have (bh-jwwls).

    Every other discovery test injects a short synthetic `ps_output`, and the one test that
    touches real `ps` asserts a NEGATIVE that passes identically whether the scan works or not.
    So `ps -eo …` losing every match token to `$COLUMNS` truncation was invisible here: a real
    seat argv is ~293 chars, and at COLUMNS=80 `--session_id` (col 229), `--bead <id>` (col 129)
    and the scope path (col 96) are ALL past the cut. `SEAT_ARGV_MARKER not in argv` then fires
    on every line and discovery returns `()` — silently, from what this module's own docstring
    calls the only mechanism that reaps a seat a killed loop left running and spending.

    COLUMNS IS SET EXPLICITLY, not inherited: without it this passes on a broken tree from any
    wide terminal, which is precisely how the sibling bug "passed serially and failed under
    `-n auto`" (pytest sets COLUMNS in its xdist workers, and nothing else guarantees it).
    """
    monkeypatch.setenv("COLUMNS", "80")
    sleeper = tmp_path / "sleeper.py"
    ready = ReadyFifo(tmp_path / "sleeper-ready.fifo")
    sleeper.write_text(
        "import os, time\n"
        "open(os.environ['SLEEPER_READY'], 'w').write('ready\\n')\n"
        "time.sleep(120)\n"
    )
    # A realistically deep hive path — the scope token has to sit past 80 columns to reproduce.
    scope = tmp_path / "workspace" / "github" / "beadhive" / "beadhive"
    scope.mkdir(parents=True)
    argv = localloop.seat_argv(
        f"{sys.executable} {sleeper}",
        "developer",
        workspace=str(scope),
        bead="bh-jwwls",
        instructions=str(scope / ".beads" / "dispatch" / "brief.md"),
        session_id="11111111-2222-3333-4444-555555555555",
    )
    assert len(" ".join(argv)) > 80, "the fixture must be long enough to be truncated"

    proc = subprocess.Popen(
        list(argv),
        start_new_session=True,
        env={**os.environ, "SLEEPER_READY": str(ready.path)},
    )
    try:
        ready.wait()  # the interpreter has exec'd, so `ps` shows the full argv from here on
        found = localloop.find_orphan_seats(["bh-jwwls"], scope=str(scope))
        assert found, "a real seat was not found through real ps — the scan is a silent no-op"
        assert proc.pid in [pid for pid, _pgid, _argv in found]
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_a_missing_ps_binary_is_named_not_left_to_an_exception_group(monkeypatch):
    """A host with no `ps` is NOT the degraded-scan case above (bh-x2yy0).

    `ps` ran and failed → warn and report nothing found; `ps` does not exist → a missing
    dependency that disables the only mechanism which reaps a seat a killed loop left running
    and spending. The loop runs its passes in a TaskGroup, so an un-named error there reaches
    the operator as a bare `ExceptionGroup` — the exact shape that cost an afternoon to
    diagnose. It must name the binary and the package.
    """

    def _no_ps(*_a, **_kw):
        raise FileNotFoundError("ps")

    monkeypatch.setattr("beadhive.run.run", _no_ps)

    with pytest.raises(RuntimeError, match="ps") as excinfo:
        localloop.find_orphan_seats(["b1"], scope="/hives/a")

    assert "procps" in str(excinfo.value), "name the package, not only the binary"


# ---- a missing seat program refuses before the claim (bh-hywm7) ------------------------------


@async_test
async def test_a_missing_seat_program_leaves_the_bead_unclaimed_in_a_real_store(
    tmp_path, make_hive
):
    """GitHub issue 39 against real `bd`: with no `bh-developer` on the seat's PATH the pass
    halts before `bd update --claim`, so the bead is still open, unassigned and unclaimed."""
    main = make_hive(tmp_path / "hive")
    epic, (bead,) = _seed(main, ["needs a developer seat"])
    before = _row(bead, main)
    empty = tmp_path / "no-seats"
    empty.mkdir()

    loop = localloop.LocalLoop(
        hive_dir=main,
        epic=epic,
        actor="dev/int",
        seat_command="bh-{role}",
        env={**os.environ, "PATH": str(empty)},
        caps=localloop.Caps(max_concurrency=1),
        claim=_claimer(main, "dev/int"),
        instructions=lambda _a, b, _r: _brief(main, b, "STUB_STATUS=done"),
    )
    report = await loop.run_pass()
    await loop.shutdown()

    assert report.decision.action == "dispatch"
    assert [role for role, _ in report.launch_refused] == ["developer"]
    assert loop.halted and report.dispatched == ()
    after = _row(bead, main)
    assert after["status"] == before["status"] == "open"
    assert not after.get("assignee") and after.get("assignee") == before.get("assignee")
    assert after.get("updated_at") == before.get("updated_at"), "nothing was written to the bead"
