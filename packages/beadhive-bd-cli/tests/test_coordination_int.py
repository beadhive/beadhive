"""Integration: :mod:`beadhive_bd_cli.coordination`'s wrappers against a REAL `bd` binary
(bh-c6dk.3; moved with the package by bh-o3xuf) — the properties runtime tiers actually depend
on, which a FakeBd transport cannot prove:

  - merge-slot acquire is genuinely EXCLUSIVE under concurrency: two simultaneous acquires
    against the same real store yield exactly one holder and one queued waiter — proven with
    real OS threads racing real `bd` subprocesses, not a canned return-code sequence.
  - `gate check` resolves timer/bead gates and LEAVES a `human` gate open, on a hive carrying
    all three at once (a mock could pass this by only ever asserting one gate's fate).
  - `gate resolve` on an already-closed gate is a no-op, not an error.
  - `merge-slot release` with the wrong holder is refused.
  - a STALE lease is reclaimed by `bd reclaim` and a LIVE (heartbeated) one is not — the
    headline durability property (5-minute lease TTL; `bd reclaim` is the only recovery when a
    holder dies). Waiting out a real 5-minute TTL is infeasible in a test, so this one drives a
    `--server`-mode store and backdates `lease_expires_at` directly via `bd sql` (only
    reachable in server mode — embedded mode refuses `bd sql`) rather than faking `bd`'s own
    judgment; `bd reclaim` still makes the real staleness call.

Every wrapper runs over the package's own :class:`beadhive_bd_cli.SubprocessBd` transport. Marked
`integration` (spins up real `bd`/Dolt) and self-skips without a `bd` binary on PATH. The
fixtures are local to this package: it never imports the root test harness.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

from beadhive_bd_cli import SubprocessBd
from beadhive_bd_cli import coordination as coord

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed"),
]

_TIMEOUT = 60


def _private_dolt_root() -> str:
    """A seeded, private Dolt root per process, so these tests never share `$HOME/.dolt`'s
    global config with other parallel workers (bh-m3bp1q)."""
    root = Path(tempfile.mkdtemp(prefix="bh-dolt-root-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    (root / ".dolt").mkdir()
    (root / ".dolt" / "config_global.json").write_text(
        json.dumps({"user.email": "beads@localhost", "user.name": "beads"})
    )
    return str(root)


# Strip every shared-server control so an embedded fixture cannot inherit a caller's deliberate
# shared-server setup or its endpoint (the root harness's `embedded_env`, kept local here).
_SHARED_SERVER_ENV = frozenset(
    {"BEADS_DOLT_SHARED_SERVER", "BEADS_SHARED_SERVER_DIR", "BEADS_DOLT_SERVER_PORT"}
)
_ENV = {key: value for key, value in os.environ.items() if key not in _SHARED_SERVER_ENV}
_ENV.setdefault("DOLT_ROOT_PATH", _private_dolt_root())

BD = SubprocessBd(timeout=_TIMEOUT, env=_ENV)


def bd(*args, cwd: Path, capture: bool = False):
    res = BD.run([str(a) for a in args], cwd, capture=True)
    if res.returncode != 0:
        raise AssertionError(f"bd {' '.join(map(str, args))} → {res.returncode}\n{res.stderr}")
    return res


def bd_json(*args, cwd: Path):
    return BD.json([str(a) for a in args], cwd)


def create(repo: Path, title: str) -> str:
    """Create a bead, return its id (quick-capture emits only the id)."""
    res = bd("q", title, cwd=repo)
    return (res.stdout or "").strip().splitlines()[-1].strip()


def _init(path, prefix):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-q", "-b", "main"], cwd=str(path), check=True, capture_output=True
    )
    subprocess.run(
        ["bd", "init", "--prefix", prefix, "--quiet"],
        cwd=str(path),
        check=True,
        capture_output=True,
        env=_ENV,
        timeout=_TIMEOUT,
    )


def _reap_dolt_server(server_dir: Path) -> None:
    """Terminate the dolt sql-server an owned-mode store started, via the pidfile bd writes
    under ``server_dir`` — keyed on this test's own dir, never a process-name match (see the
    root harness's ``reap_dolt_server`` for why ``bd dolt stop`` cannot do this job)."""
    pid_file = server_dir / "dolt-server.pid"
    if not pid_file.is_file():
        return
    with contextlib.suppress(OSError, ValueError, json.JSONDecodeError):
        pid = int(pid_file.read_text().strip())
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
            for _ in range(50):
                time.sleep(0.1)
                os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)


# ---- merge-slot: exclusivity under real concurrency ------------------------------------------


def test_merge_slot_acquire_is_exclusive_under_concurrency(tmp_path):
    _init(tmp_path, "cc")
    assert coord.merge_slot_create(BD, tmp_path) is True

    outcomes: dict[str, coord.SlotAcquireResult] = {}

    def go(name):
        outcomes[name] = coord.merge_slot_acquire(BD, tmp_path, name, wait=True)

    t1 = threading.Thread(target=go, args=("agentA",))
    t2 = threading.Thread(target=go, args=("agentB",))
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    winners = [n for n, r in outcomes.items() if r.acquired]
    losers = [n for n, r in outcomes.items() if not r.acquired]
    assert len(winners) == 1, outcomes  # EXACTLY one holder, never zero, never both
    assert len(losers) == 1, outcomes
    loser = outcomes[losers[0]]
    assert loser.waiting is True  # the loser queued, it wasn't just refused
    assert loser.position == 1

    status = coord.merge_slot_check(BD, tmp_path)
    assert status.held is True
    assert status.holder == winners[0]
    assert status.waiters == (losers[0],)  # EXACTLY one queued waiter, no duplicates/drops


def test_merge_slot_release_wrong_holder_fails_for_real(tmp_path):
    _init(tmp_path, "cc")
    coord.merge_slot_create(BD, tmp_path)
    won = coord.merge_slot_acquire(BD, tmp_path, "real-holder")
    assert won.acquired is True

    refused = coord.merge_slot_release(BD, tmp_path, holder="impostor")
    assert refused.ok is False
    assert "real-holder" in refused.error  # names the ACTUAL holder, not a generic refusal

    # the slot is provably still held — the failed release changed nothing
    assert coord.merge_slot_check(BD, tmp_path).holder == "real-holder"

    released = coord.merge_slot_release(BD, tmp_path, holder="real-holder")
    assert released.ok is True
    assert coord.merge_slot_check(BD, tmp_path).held is False


# ---- gate: check resolves timer/bead, leaves human open ---------------------------------------


def test_gate_check_resolves_timer_and_bead_gates_leaves_human_open(tmp_path):
    _init(tmp_path, "gg")
    human_target = create(tmp_path, "blocked by human gate")
    timer_target = create(tmp_path, "blocked by timer gate")
    bead_target = create(tmp_path, "blocked by bead gate")
    watched = create(tmp_path, "the watched bead")
    bd("close", watched, cwd=tmp_path, capture=True)  # so the bead gate's condition is already met

    human = coord.gate_create(BD, tmp_path, blocks=human_target, gate_type="human", reason="review")
    timer = coord.gate_create(BD, tmp_path, blocks=timer_target, gate_type="timer", timeout="1ns")
    beadg = coord.gate_create(BD, tmp_path, blocks=bead_target, gate_type="bead", await_id=watched)
    assert human.ok and timer.ok and beadg.ok

    time.sleep(1)  # let the 1ns timer actually elapse in wall-clock terms

    result = coord.gate_check(BD, tmp_path)
    assert result.ok is True
    assert result.resolved == 2  # timer + bead, NOT human

    def gate_status(gate_id):
        rows = bd_json("gate", "list", "--all", cwd=tmp_path) or []
        return next(r["status"] for r in rows if r["id"] == gate_id)

    assert gate_status(timer.gate_id) == "closed"
    assert gate_status(beadg.gate_id) == "closed"
    assert gate_status(human.gate_id) == "open"  # the property: human gates are left alone


def test_gate_resolve_already_resolved_is_a_noop_not_an_error(tmp_path):
    _init(tmp_path, "gg")
    target = create(tmp_path, "gated bead")
    g = coord.gate_create(BD, tmp_path, blocks=target, gate_type="human", reason="first reason")
    assert g.ok

    first = coord.gate_resolve(BD, tmp_path, g.gate_id, reason="first reason")
    assert first.ok is True

    def _gate_row():
        rows = bd_json("gate", "list", "--all", cwd=tmp_path) or []
        return next(r for r in rows if r["id"] == g.gate_id)

    before = _gate_row()

    second = coord.gate_resolve(BD, tmp_path, g.gate_id, reason="a completely different reason")
    assert second.ok is True  # failure mode: NOT an error to resolve twice

    after = _gate_row()
    assert after["close_reason"] == before["close_reason"]  # the redundant call changed nothing


# ---- reclaim: stale reverted, live (heartbeated) untouched -------------------------------------


def _init_server(path, prefix):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["bd", "init", "--server", "--prefix", prefix, "--non-interactive"],
        cwd=str(path),
        check=True,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        env=_ENV,
    )


@pytest.fixture
def server_store(tmp_path):
    """An owned-mode (`bd init --server`) store whose sql-server is reaped by a FINALIZER.

    Was a `finally:` running `bd … dolt stop` with `check=False` (bh-5mc8g). Two problems, both
    already established by bh-cbou: `bd dolt stop` resolves the server through
    `.beads/metadata.json`'s `dolt_mode` and refuses outright in some states — and with
    `check=False` that refusal was swallowed, leaving a real sql-server running against a tmp dir
    pytest then deleted (observed orphaned, reparented to PID 1, from this exact test). A
    finalizer also runs when the test fails partway, which a `finally` inside the body only does
    if the body was reached at all.

    Kills by the pidfile bd writes at `<store>/.beads/dolt-server.pid` (measured against a real
    bd for owned mode — the same file name shared mode puts under `BEADS_SHARED_SERVER_DIR`), so
    it can never name anything but this test's own server."""
    yield tmp_path
    _reap_dolt_server(tmp_path / ".beads")


def _backdate_lease(path, bead_id, sql_timestamp):
    res = subprocess.run(
        [
            "bd",
            "-C",
            str(path),
            "sql",
            f"UPDATE leases SET lease_expires_at = '{sql_timestamp}' WHERE issue_id = '{bead_id}'",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
    )
    return res


def test_reclaim_reverts_stale_lease_and_leaves_a_heartbeated_one_untouched(server_store):
    tmp_path = server_store
    _init_server(tmp_path, "ls")
    stale = create(tmp_path, "dead worker's bead")
    live = create(tmp_path, "live worker's bead")
    bd("update", stale, "--claim", cwd=tmp_path, capture=True)
    bd("update", live, "--claim", cwd=tmp_path, capture=True)

    # simulate the dead holder: its lease is 5 minutes old and was never renewed. Backdate
    # directly in the `leases` table (only reachable via `bd sql`, only available in
    # server mode) rather than waiting out a real TTL — `bd reclaim` still makes the call.
    _backdate_lease(tmp_path, stale, "2000-01-01 00:00:00")
    # the live holder heartbeats right before reclaim runs, exactly like a real worker would
    hb = coord.heartbeat(BD, tmp_path, live)
    assert hb.ok is True

    got = coord.reclaim(BD, tmp_path, older_than="0s")

    assert got.ok is True
    assert got.reclaimed_ids == (stale,)  # EXACTLY the stale one
    assert live not in got.reclaimed_ids  # the heartbeated one is untouched

    assert bd_json("show", stale, cwd=tmp_path)[0]["status"] == "open"
    assert bd_json("show", stale, cwd=tmp_path)[0].get("assignee") in (None, "")
    live_row = bd_json("show", live, cwd=tmp_path)[0]
    assert live_row["status"] == "in_progress"
    assert live_row.get("assignee")


# ---- claim: bd's atomic --claim, driven through CliLeases (bh-rwjxt) --------------------------


def test_two_concurrent_claimers_exactly_one_wins_and_the_loser_declines_cleanly(server_store):
    """`bd update --claim` is an atomic compare-and-set (bd >= 1.3.0, ADR Decision 5): of several
    drivers racing ONE bead against a real server-mode store, exactly one gets exit 0 and every
    other gets a non-zero exit, which `CliLeases.acquire` reports as `WriteFailed` — the clean
    lost-race decline `LifecycleCommands.try_claim` turns into ``False``, never a crash."""
    from beadhive_bd_cli import CliLeases
    from beadhive_core import WriteFailed

    tmp_path = server_store
    _init_server(tmp_path, "cl")
    bead = create(tmp_path, "contended bead")
    leases = CliLeases(BD, tmp_path)
    racers = [f"dev/racer-{i}" for i in range(4)]
    barrier = threading.Barrier(len(racers))
    outcomes: dict[str, str] = {}

    def go(actor):
        barrier.wait(timeout=30)  # every racer arrives before any of them claims
        try:
            leases.acquire(bead, actor=actor)
            outcomes[actor] = "won"
        except WriteFailed:
            outcomes[actor] = "declined"

    threads = [threading.Thread(target=go, args=(actor,)) for actor in racers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert sorted(outcomes) == sorted(racers), outcomes  # nobody crashed or hung
    winners = [actor for actor, outcome in outcomes.items() if outcome == "won"]
    assert len(winners) == 1, outcomes  # EXACTLY one holder, never zero, never several
    assert list(outcomes.values()).count("declined") == len(racers) - 1

    row = bd_json("show", bead, cwd=tmp_path)[0]
    assert row["status"] == "in_progress"
    assert row["assignee"] == winners[0]  # the store agrees with the believed winner

    # idempotent for the same actor: the winner re-claiming is a no-op success, not a decline
    leases.acquire(bead, actor=winners[0])
