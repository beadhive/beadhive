"""``open`` + ``work.integration.mode: shared``, amendments 1 and 2 (bh-vx6qni.4): review state
off the writer as a label swap plus a comment event, ``gate list`` / ``gate show`` as reads, and
a submit refused midway that leaves no orphan open gate and says what it wrote.

One test (or parametrized test) per outcome-table row; the real-bd end to end is
``tests/test_open_shared_gates_int.py``. Fakes only: bd records its calls and never runs, no
hive, no network, and no clock is read (the event time is a constant).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from beadhive import (
    bd,
    bd_cli,
    engine,
    fence_data,
    guard,
    work_logic,
    work_metrics,
    work_next,
    work_submission,
    write_policy,
)
from test_open_shared_operations import (  # noqa: F401 - the autouse isolation fixture
    HELD,
    HELD_LEASE,
    PREFIX,
    RELEASED,
    UNNAMED,
    _entry,
    _isolated,
    _policy,
)

BEAD = "os-1"
SHA = "0123abc"
AT = "2026-12-07T12:00:00+00:00"


@pytest.fixture
def frame(tmp_path, monkeypatch):
    """A replica whose bd records every call and answers ``show`` with the bead's labels;
    ``set(policy, mode, where)`` picks its open context (``where=None``: this host is the
    writer)."""
    hive = tmp_path / "hive"
    hive.mkdir()
    subprocess.run(["git", "init", "-q", str(hive)], check=True)
    calls: list[list[str]] = []
    labels = {"current": ["review:changes-requested"]}

    def run(cmd, **_k):
        calls.append([str(c) for c in cmd])
        out = ""
        if "show" in cmd and "--json" in cmd:
            out = json.dumps([{"id": BEAD, "labels": labels["current"]}])
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(bd, "_run", run)
    monkeypatch.setattr(engine, "_id_mode", lambda _cwd: "")
    monkeypatch.setattr(fence_data, "ensure_replica_ident", lambda d, **k: None)
    monkeypatch.setattr(bd_cli, "_utc_now", lambda: AT)

    def set_frame(policy="open", mode="shared", where=HELD):
        open_write = (
            write_policy.OpenWrite(_policy(policy), where, _entry(mode))
            if where is not None and policy == "open"
            else None
        )
        monkeypatch.setattr(write_policy, "open_write", lambda *_a, **_k: open_write)
        return hive

    set_frame.calls = calls
    return set_frame


def _bd_args(call: list[str]) -> list[str]:
    """A recorded bd command without ``bd`` and its ``-C <dir>`` / ``--actor <name>`` flags."""
    args = call[1:]
    while args and args[0] in ("-C", "--actor", "--db"):
        args = args[2:]
    return args


# ---- row: gate list / gate show are reads; gate check stays a write --------------------------


@pytest.mark.parametrize(
    ("args", "write"),
    [
        (["gate", "list", "--limit", "0", "--all", "--json"], False),
        (["gate", "list"], False),
        (["--actor", "dev/a", "gate", "show", "os-g1", "--json"], False),
        (["gate", "check", "--dry-run"], True),
        (["gate", "check"], True),
        (["gate", "create", "--blocks", BEAD, "--reason", f"bh:review {SHA}"], True),
        (["gate", "resolve", "os-g1"], True),
        (["gate"], True),
        (["gate", "--unknown", "list"], True),
    ],
)
def test_gate_list_and_show_are_reads_and_every_other_gate_subcommand_a_write(args, write):
    assert guard.is_bd_write(args) is write


@pytest.mark.parametrize("where", [HELD, HELD_LEASE, RELEASED], ids=["cut-over", "lease", "none"])
@pytest.mark.parametrize("mode", ["shared", "local"])
def test_a_non_writer_lists_and_shows_gates_as_reads(frame, capsys, where, mode):
    """The lifecycle verbs' gate reads (claim and merge's intake-hold guard, submit's
    supersede, resume, approve, bounce) run off the writer like any read: no open decision, no
    identity, no readiness warning."""
    hive = frame("open", mode, where)
    reads = (
        ["gate", "list", "--limit", "0", "--all"],
        ["gate", "show", "os-g1"],
        ["sql", "SELECT id FROM issues"],  # the narrowing gate lookup (bh-s0g8rw)
    )
    for args in reads:
        result = engine.BdEngine().invoke([*args, "--json"], cwd=hive, capture=True)
        assert result.returncode == 0, result.stderr
    assert [_bd_args(c)[:-1] for c in frame.calls] == list(reads)
    assert "⚠" not in capsys.readouterr().err


def test_gate_check_off_the_writer_is_refused_as_before(frame):
    hive = frame("open", "shared")
    result = engine.BdEngine().invoke(["gate", "check"], cwd=hive, capture=True)
    assert result.returncode == 1 and frame.calls == []
    assert "`bd gate check`" in result.stderr


def test_an_intake_hold_gate_is_seen_off_the_writer_and_refuses_the_claim(frame, monkeypatch):
    hive = frame("open", "shared")
    hold = {
        "id": "os-h1",
        "status": "open",
        "description": f"blocks {BEAD}\n\nReason: intake-hold: bound report",
    }

    def run(cmd, **_k):
        frame.calls.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, 0, json.dumps([hold]), "")

    monkeypatch.setattr(bd, "_run", run)
    with pytest.raises(typer.Exit):
        work_logic._guard_not_held_report(BEAD, hive)
    # The narrowing query reaches bd off the writer (not refused as a write); this fake cannot
    # answer it, so the listing follows.
    query, listing = (_bd_args(c) for c in frame.calls[:2])
    assert query[0] == "sql" and query[1].startswith("SELECT ")
    assert listing[:2] == ["gate", "list"]


# ---- rows: review state -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("policy", "mode", "where", "comment"),
    [
        ("open", "shared", HELD, True),
        ("open", "shared", HELD_LEASE, True),
        ("open", "shared", None, False),  # the writer
        ("open", "local", HELD, False),
        ("open", None, HELD, False),
        ("open", "shared", RELEASED, False),  # a released lease: set-state, refused as before
        ("open", "shared", UNNAMED, False),
        ("fenced", "shared", HELD, False),
        ("forward", "shared", HELD, False),
    ],
)
def test_review_state_is_a_comment_event_only_off_the_writer_under_open_shared(
    frame, policy, mode, where, comment
):
    hive = frame(policy, mode, where)
    assert write_policy.records_state_as_comment(hive) is comment


def test_an_unreadable_fence_keeps_set_state(frame, monkeypatch):
    hive = frame()

    def unreadable(*_a, **_k):
        raise RuntimeError("bh_writer unreadable")

    monkeypatch.setattr(write_policy, "open_write", unreadable)
    assert write_policy.records_state_as_comment(hive) is False


@pytest.mark.parametrize("where", [HELD, HELD_LEASE], ids=["cut-over", "lease-gated"])
def test_off_the_writer_review_state_is_a_label_swap_and_comment_with_no_set_state(
    frame, capsys, where
):
    """Row: open + shared, a non-writer, held by another frame — submit / approve / bounce /
    resume review state is a label swap plus a comment event; no set-state, no child create.
    The writes pass the open decision as plain ``label`` / ``comment`` operations."""
    hive = frame("open", "shared", where)

    states = bd_cli.state_operations(hive)
    states.set_state(BEAD, "review", "pending", reason=f"submitted {SHA}", actor="dev/a")

    writes = [_bd_args(c) for c in frame.calls if "show" not in c]
    assert writes[:2] == [
        ["label", "add", BEAD, "review:pending"],
        ["label", "remove", BEAD, "review:changes-requested"],
    ]
    [comment] = [args for args in writes if args[:2] == ["comments", "add"]]
    event = work_metrics.importlib.import_module("beadhive_core").state_event_from_comment(
        {"id": "c1", "issue_id": BEAD, "text": comment[3]}
    )
    assert event["title"] == "State change: review → pending"
    assert (event["sha"], event["actor"], event["created_at"]) == (SHA, "dev/a", AT)
    assert not any("set-state" in args for args in writes)
    assert not any(args[:1] == ["create"] for args in writes)
    err = capsys.readouterr().err
    assert err.count("⚠ os: write policy open") == 1  # one readiness warning per command


@pytest.mark.parametrize(
    ("policy", "mode", "where"),
    [
        ("open", "shared", None),
        ("open", "local", None),
        ("fenced", "shared", None),
        ("fenced", "local", HELD),
    ],
    ids=["writer-shared", "writer-local", "writer-fenced", "fenced-non-writer"],
)
def test_a_writer_and_every_other_mode_keep_set_state_exactly_as_today(frame, policy, mode, where):
    hive = frame(policy, mode, where)

    states = bd_cli.state_operations(hive)

    assert type(states).__name__ == "CliStateOperations"
    states.set_state(BEAD, "review", "pending", reason=f"submitted {SHA}", actor="dev/a")
    assert [_bd_args(c) for c in frame.calls] == [
        ["set-state", BEAD, "review=pending", "--reason", f"submitted {SHA}"]
    ]


def test_open_local_off_the_writer_still_refuses_set_state(frame):
    """Not open + shared: review state stays set-state, whose child event bead stays refused."""
    hive = frame("open", "local")
    result = engine.BdEngine().invoke(
        ["set-state", BEAD, "review=pending", "--reason", "x"], cwd=hive, capture=True
    )
    assert result.returncode == 1 and frame.calls == []


# ---- row: work_next and the metrics read events from comments and event beads alike ----------


def _bead_event(bead: str, n: int, value: str, at: str, reason: str = "") -> dict:
    return {
        "id": f"{bead}.{n}",
        "issue_type": "event",
        "title": f"State change: review → {value}",
        "description": f"Set review to {value}" + (f"\n\nReason: {reason}" if reason else ""),
        "created_at": at,
    }


def _comment(n: int, value: str, at: str, reason: str = "") -> dict:
    core = work_metrics.importlib.import_module("beadhive_core")
    text = core.state_event_comment("review", value, reason=reason, actor="r/b", at=at)
    return {"id": f"c{n}", "issue_id": BEAD, "text": text, "created_at": at}


@pytest.fixture
def history(monkeypatch):
    """`BEAD`'s event beads (written on the writer) and its comments (written off it)."""
    state = {
        "events": [_bead_event(BEAD, 1, "pending", "2026-12-07T10:00:00Z", f"submitted {SHA}")],
        "comments": [
            {"id": "c0", "issue_id": BEAD, "text": "lgtm", "created_at": "2026-12-07T10:30:00Z"},
            _comment(1, "changes-requested", "2026-12-07T11:00:00Z", "changes requested by r/b"),
            _comment(2, "pending", "2026-12-07T11:30:00Z", "submitted 4567def"),
            _comment(3, "changes-requested", "2026-12-07T12:00:00Z", "changes requested by r/b"),
        ],
        "shared": True,
        "comment_reads": 0,
    }
    monkeypatch.setattr(bd, "child_rows", lambda *_a, **_k: list(state["events"]))

    class Routes:
        def comment_rows(self, bead):
            state["comment_reads"] += 1
            return list(state["comments"])

    monkeypatch.setattr(bd_cli, "routes", lambda _cwd: Routes())
    monkeypatch.setattr(write_policy, "runs_shared", lambda *_a, **_k: state["shared"])
    return state


def test_the_flow_events_read_comment_events_beside_the_event_beads(history):
    events = work_metrics.flow_events(BEAD, "/hive")

    assert [e["title"].split("→ ")[1] for e in events] == [
        "pending",
        "changes-requested",
        "pending",
        "changes-requested",
    ]
    assert sum(1 for e in events if work_metrics.is_changes_requested(e)) == 2  # rework
    assert work_metrics.review_pending_at(events) == work_metrics.parse_ts("2026-12-07T10:00:00Z")


def test_work_next_counts_a_comment_event_like_an_event_bead(history):
    events = work_metrics.flow_events(BEAD, "/hive")

    # the comment-recorded resubmit (pending) ends the earlier strike; one bounce after it counts
    assert work_next.attempt_count(events, "resume") == 1
    history["comments"] = history["comments"][:2]
    assert work_next.attempt_count(work_metrics.flow_events(BEAD, "/hive"), "resume") == 1
    history["comments"] = []
    assert work_next.attempt_count(work_metrics.flow_events(BEAD, "/hive"), "resume") == 0


def test_a_hive_without_the_mode_never_reads_comments(history):
    history["shared"] = False
    assert len(work_metrics.flow_events(BEAD, "/hive")) == 1
    assert history["comment_reads"] == 0


def test_an_unreadable_comment_list_leaves_the_event_bead_history(history, monkeypatch):
    class Failing:
        def comment_rows(self, bead):
            return None

    monkeypatch.setattr(bd_cli, "routes", lambda _cwd: Failing())
    assert len(work_metrics.flow_events(BEAD, "/hive")) == 1


# ---- row: a submit write refused midway -> no orphan open gate; the message says what -------


def _api(open_gates, *, resolve_rc=0, resolved_gates=()):
    resolved: list[tuple[str, str]] = []

    def refused_mark(*_a, **_k):
        typer.echo("✗ failed to set review state — not submitted", err=True)
        raise typer.Exit(1)

    def gate_resolve(gate_id, reason=""):
        resolved.append((gate_id, reason))
        return subprocess.CompletedProcess([], resolve_rc, "", "")

    api = SimpleNamespace(
        typer=typer,
        work_lifecycle=SimpleNamespace(mark_submitted=refused_mark),
        work_logic=SimpleNamespace(
            review_gates=lambda bead, main: (open_gates, list(resolved_gates))
        ),
        bd_cli=SimpleNamespace(routes=lambda main: SimpleNamespace(gate_resolve=gate_resolve)),
    )
    return api, resolved


def _gate(gate_id: str, sha: str) -> dict:
    return {
        "id": gate_id,
        "status": "open",
        "description": f"blocks {BEAD}\n\nReason: bh:review {sha}",
    }


def _mark(api, reuse):
    return work_submission._mark_submitted(api, {}, "", {}, Path("/m"), BEAD, SHA, "dev/a", reuse)


def test_a_refused_review_state_resolves_the_gate_this_submit_opened(capsys):
    api, resolved = _api([_gate("os-g9", SHA), _gate("os-g1", "fedcba9")])

    with pytest.raises(typer.Exit):
        _mark(api, reuse=False)

    assert resolved == [("os-g9", f"submit {SHA} refused before review=pending")]
    err = capsys.readouterr().err
    assert "nothing submitted" not in err
    assert "✗ failed to set review state — not submitted" in err
    assert f"written: review gate os-g9 for {SHA}, resolved again — no open review gate" in err
    assert "this submit recorded no commit linkage" in err


def test_a_gate_that_cannot_be_resolved_again_is_named_as_still_open(capsys):
    api, _resolved = _api([_gate("os-g9", SHA)], resolve_rc=1)

    with pytest.raises(typer.Exit):
        _mark(api, reuse=False)

    assert "could not resolve os-g9 again, so it stays open" in capsys.readouterr().err


def test_a_gate_that_cannot_be_listed_again_is_named_as_possibly_open(capsys):
    api, resolved = _api([])

    with pytest.raises(typer.Exit):
        _mark(api, reuse=False)

    assert resolved == []
    assert "could not be listed again, so it may still be open" in capsys.readouterr().err


def test_a_reused_gate_is_not_this_submits_write_and_stays_open(capsys):
    api, resolved = _api([_gate("os-g9", SHA)])

    with pytest.raises(typer.Exit):
        _mark(api, reuse=True)

    assert resolved == []
    assert "os-g9 was already open for 0123abc before this submit" in capsys.readouterr().err


def _superseded(gate_id: str, old_sha: str, by: str) -> dict:
    gate = {**_gate(gate_id, old_sha), "status": "closed"}
    return {**gate, "close_reason": f"superseded by resubmit {by}"}


@pytest.mark.parametrize("reuse", [False, True], ids=["opened", "reused"])
def test_a_refused_review_state_names_the_gates_this_submit_superseded(capsys, reuse):
    """The gates this submit resolved as superseded stay resolved, and the message says so (N5);
    a gate superseded by another sha, or resolved for another reason, is not this submit's."""
    resolved_gates = [
        _superseded("os-g1", "fedcba9", SHA),
        _superseded("os-g2", "1111111", "2222222"),
        {**_gate("os-g3", "3333333"), "status": "closed", "close_reason": "approved"},
    ]
    api, _resolved = _api([_gate("os-g9", SHA)], resolved_gates=resolved_gates)

    with pytest.raises(typer.Exit):
        _mark(api, reuse=reuse)

    err = capsys.readouterr().err
    assert f"superseded review gate(s) os-g1 stay resolved for {SHA}" in err
    assert "os-g2" not in err and "os-g3" not in err
    assert "this submit recorded no commit linkage" in err


def test_a_refused_review_state_with_nothing_superseded_names_none(capsys):
    api, _resolved = _api([_gate("os-g9", SHA)])

    with pytest.raises(typer.Exit):
        _mark(api, reuse=False)

    assert "superseded" not in capsys.readouterr().err


def test_a_refused_gate_create_names_the_gates_it_superseded(monkeypatch, capsys):
    stale = _gate("os-g1", "fedcba9")

    class Routes:
        def gates_naming(self, _bead, include_resolved=False):
            return [stale]

        def gate_resolve(self, gate_id, reason=""):
            return subprocess.CompletedProcess([], 0, "", "")

        def gate_create(self, *_a, **_k):
            return subprocess.CompletedProcess([], 1, "", "refused")

    monkeypatch.setattr(work_logic.bd_cli, "routes", lambda _main: Routes())
    monkeypatch.setattr(work_logic, "_gate_opened_despite_dep_refusal", lambda *_a: False)

    with pytest.raises(typer.Exit):
        work_logic.ensure_review_gate(Path("/m"), BEAD, SHA, "human")

    err = capsys.readouterr().err
    assert "✗ failed to open review gate — not submitted; superseded review gate(s) os-g1" in err
    assert "nothing submitted" not in err


def test_the_review_sha_is_the_newest_review_gate(monkeypatch):
    older = {**_gate("os-g1", "1111111"), "created_at": "2026-12-07T10:00:00Z"}
    newer = {**_gate("os-g2", "2222222"), "created_at": "2026-12-07T11:00:00Z"}
    monkeypatch.setattr(work_logic, "review_gates", lambda *_a: ([], [newer, older]))
    assert work_logic.review_sha(BEAD, "/m") == "2222222"
    monkeypatch.setattr(work_logic, "review_gates", lambda *_a: ([older], [newer]))
    assert work_logic.review_sha(BEAD, "/m") == "1111111"
    monkeypatch.setattr(work_logic, "review_gates", lambda *_a: ([], []))
    assert work_logic.review_sha(BEAD, "/m") == ""
