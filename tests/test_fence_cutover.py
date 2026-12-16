"""Pure pieces of the per-hive cutover (bh-oarxp): C1/C2 agreement, the R2 floor, the record
trailer, and the R3 statement shape; plus C1's legacy-carrier refusals through the product
cutover over the HQ storage port's fakes (bh-utvyj). The engine-backed C1–C6 / R1–R5 runs are
in ``tests/test_fence_cutover_int.py``."""

from __future__ import annotations

import json

import pytest

from beadhive import fence_cutover as fc
from beadhive import fence_schema as fs
from beadhive.host_lease_contracts import EpochFence
from beadhive.writer_adopt import PlacementView, WriterRow


def test_c1_agreement_seeds_at_the_shared_epoch_without_a_bump():
    assert fc._agree("bh", "a", EpochFence(221, "a", 0), PlacementView("a", 221)) == 221


@pytest.mark.parametrize(
    ("fence", "placed", "match"),
    [
        (None, PlacementView("a", 3), "never been adopted"),
        (EpochFence(3, "a"), None, "no live placement"),
        (EpochFence(3, "a"), PlacementView("a", 4), r"disagree \(placement_ahead\)"),
        (EpochFence(4, "a"), PlacementView("a", 3), "disagree"),
        (EpochFence(3, "b"), PlacementView("a", 3), "disagree"),
        (EpochFence(3, "b"), PlacementView("b", 3), "only the current holder"),
    ],
)
def test_c1_refuses_every_disagreement_with_a_legacy_adopt_pointer(fence, placed, match):
    with pytest.raises(fc.CutoverRefused, match=match) as info:
        fc._agree("bh", "a", fence, placed)
    assert "bh host lease adopt bh" in str(info.value)


def test_r2_floor_is_the_max_of_every_carrier_and_history():
    floor = fc._floor(
        7,  # DoltHistory.history_max_epoch(), read by rollback (bh-3kl1k)
        WriterRow("a", 7),
        EpochFence(7, "a", 3),
        PlacementView("a", 7),
        prefix="bh",
        host_id="a",
    )
    assert floor == 7


@pytest.mark.parametrize(
    ("history", "writer", "fence", "placed"),
    [
        (9, WriterRow("a", 7), EpochFence(7, "a"), PlacementView("a", 7)),  # epoch_regressed
        (7, WriterRow("a", 7), EpochFence(8, "a"), PlacementView("a", 8)),  # legacy adopt ahead
        (7, WriterRow("a", 7), EpochFence(6, "a"), PlacementView("a", 7)),  # ref below
        (7, WriterRow("a", 7), None, PlacementView("a", 7)),
        (7, WriterRow("a", 7), EpochFence(7, "a"), None),
        (7, WriterRow("a", 7), EpochFence(7, "b"), PlacementView("a", 7)),
    ],
)
def test_r2_refuses_a_below_floor_state(history, writer, fence, placed):
    with pytest.raises(fc.CutoverRefused, match="below-floor.*bh host lease adopt bh"):
        fc._floor(history, writer, fence, placed, prefix="bh", host_id="a")


def test_the_record_trailer_round_trips():
    line = fc._trailer(hive="bh", epoch=221, holder="host-1", ref_sha="abc123")
    message = f"{fc.CUTOVER_COMMIT_PREFIX} at 221\n\n{line}\n"
    assert fc.parse_trailer(message) == {
        "hive": "bh",
        "epoch": "221",
        "holder": "host-1",
        "ref": "abc123",
    }
    assert fc.parse_trailer("routine commit") == {}


def test_rollback_drops_every_trigger_and_the_tables_but_keeps_the_ignore_row():
    statements = fc.fence_schema.rollback_statements()
    dropped = {s.split()[-1] for s in statements if s.startswith("DROP TRIGGER")}
    assert set(fs.trigger_names()) < dropped  # the v66 44, and the v74 tables' 12 (IF EXISTS)
    assert dropped == set(fs.trigger_names(fs.GUARDED_IF_PRESENT)) and len(dropped) == 56
    tables = [s.split()[-1] for s in statements if s.startswith("DROP TABLE")]
    assert tables == ["bh_write_mark", "bh_epoch_live", "bh_writer"]  # FK child first
    assert f"DROP PROCEDURE IF EXISTS {fs.GUARD_PROCEDURE}" in statements
    assert not any("dolt_ignore" in s for s in statements)
    assert fs.drop_ident_statements() == ["DROP TABLE IF EXISTS bh_local_ident"]


def test_the_cutover_sentinel_marks_the_seed_epoch():
    assert fs.cutover_sentinel_statements(221) == [
        "INSERT INTO bh_write_mark (id, epoch, tbl) VALUES ('cutover-221', 221, 'bh_writer')"
    ]


def test_status_findings_include_a_short_guard_and_unreadable_parts():
    from beadhive.fence_data import GuardReport

    short = GuardReport(present=frozenset({"bh_writer_monotonic"}), procedure=False)
    st = fc.FenceStatus("bh", cut_over=True, guard=short, errors=("refs/bh/epoch unreadable",))
    findings = st.findings()
    assert findings[0] == "refs/bh/epoch unreadable"
    assert findings[1].startswith("guard: 1 of 44")
    assert st.as_dict()["trigger_count"] == 1


def test_the_verb_is_hidden_from_help_and_validates_its_action():
    from typer.testing import CliRunner

    from beadhive.cli import app

    runner = CliRunner()
    env = {"COLUMNS": "200", "BH_SKIP_SETUP_CHECK": "1", "NO_COLOR": "1"}
    for args in ([], ["hive"]):
        shown = runner.invoke(app, [*args, "--help"], env=env)
        assert shown.exit_code == 0 and "fence" not in shown.output.split("Commands")[-1]
    bogus = runner.invoke(app, ["hive", "fence", "adopt", "bh"], env=env)
    assert bogus.exit_code == 2 and "unknown action" in bogus.output
    misplaced = runner.invoke(app, ["hive", "fence", "status", "bh", "--others-published"], env=env)
    assert misplaced.exit_code == 2 and "cutover only" in misplaced.output


# ---- bh doctor (the writer-fence section and its warnings) ----------------------------------


def _audit(**kw):
    from beadhive.fence_audit import FenceAudit

    base = dict(ref="origin/main", head="h" * 32, cut_over=True, writer_frame="a", writer_epoch=7)
    return FenceAudit(**{**base, "live_epoch": 7, **kw})


def test_doctor_reports_the_fence_audit_and_trigger_count_for_a_cut_over_hive(
    monkeypatch, tmp_path, capsys
):
    from beadhive import doctor, fence_data, host_adopt
    from beadhive.fence_data import GuardReport

    node = fence_data.FenceNode(engine=None)  # type: ignore[arg-type] - status is stubbed
    monkeypatch.setattr(host_adopt, "fence_data_for", lambda prefix, path: node)
    monkeypatch.setattr(doctor.guard, "primary_state", lambda **kw: None)
    seen = {}

    def fake_status(n, *, prefix, placement=None, ref=None):
        seen["args"] = (n, prefix, placement, ref)
        return fc.FenceStatus(
            prefix,
            cut_over=True,
            writer=WriterRow("a", 7),
            record=fc.CutoverRecord(prefix, 7, "a", "c" * 32, "r" * 40),
            audit=_audit(stale_mark_count=2, placement_epoch=8, placement_frame="b"),
            guard=GuardReport(present=frozenset(fs.trigger_names()[:43]), procedure=True),
        )

    monkeypatch.setattr(fc, "status", fake_status)
    doctor._fence_status_cache.clear()
    status = doctor._writer_fence_status({}, {"prefix": "bh"}, tmp_path)
    assert seen["args"] == (node, "bh", None, None)
    assert status["epoch"] == 7 and status["trigger_count"] == 43
    assert status["cutover"]["ref_sha"] == "r" * 40
    audit = status["fence_audit"]
    assert (audit["stale_marks"], audit["epoch_regressed"], audit["placement_ahead"]) == (
        2,
        False,
        True,
    )
    warns = doctor._writer_fence_warnings(status)
    assert any("stale_marks: 2" in w for w in warns)
    assert any("guard: 43 of 44" in w for w in warns)
    assert not any("placement_ahead" in w for w in warns)  # the adopt-incomplete warning owns it
    assert doctor._writer_fence_status({}, {"prefix": "bh"}, tmp_path) is status  # one read

    doctor._render_writer_fence([status])
    out = capsys.readouterr().out
    assert "# Writer fence" in out and "triggers        43 of 44" in out
    assert "stale_marks=2" in out and "placement_ahead=True" in out


def test_doctor_is_silent_for_a_legacy_hive(monkeypatch, tmp_path, capsys):
    from beadhive import doctor, host_adopt

    monkeypatch.setattr(host_adopt, "fence_data_for", lambda prefix, path: None)
    doctor._fence_status_cache.clear()
    assert doctor._writer_fence_status({}, {"prefix": "bh"}, tmp_path) is None
    assert doctor._writer_fence_warnings(None) == []
    doctor._render_writer_fence([])
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("hives", "rows"),
    [(3, ["p0", "p1"]), (6, ["p0", "p1", "p3", "p4"])],
    ids=["N", "2N"],
)
def test_the_writer_fence_section_reads_each_hive_once_under_the_worker_cap(
    monkeypatch, tmp_path, hives, rows
):
    """bh-6kjvwd: one status per hive on disk (every third is legacy), ``managed_repos`` order,
    at most ``_FENCE_WORKERS`` at once and that many really at once (the first two meet at a
    barrier, which a sequential loop would never pass)."""
    import threading

    from beadhive import doctor

    monkeypatch.setattr(doctor, "_FENCE_WORKERS", 2)
    monkeypatch.setattr(doctor, "workspace_root", lambda: tmp_path)
    entries = [
        {"provider": "gh", "org": "o", "repo": f"r{i}", "prefix": f"p{i}"} for i in range(hives)
    ]
    for e in entries:
        (tmp_path / "gh" / "o" / e["repo"]).mkdir(parents=True)
    missing = {"provider": "gh", "org": "o", "repo": "gone", "prefix": "gone"}
    lock, meet = threading.Lock(), threading.Barrier(2, timeout=60)
    calls: list[str] = []
    flight = {"now": 0, "peak": 0}

    def status(cfg, entry, path):
        assert path == tmp_path / "gh" / "o" / entry["repo"]
        with lock:
            calls.append(entry["prefix"])
            arrival = len(calls)
            flight["now"] += 1
            flight["peak"] = max(flight["peak"], flight["now"])
        if arrival <= 2:
            meet.wait()
        with lock:
            flight["now"] -= 1
        return None if int(entry["prefix"][1:]) % 3 == 2 else {"hive": entry["prefix"]}

    monkeypatch.setattr(doctor, "_writer_fence_status", status)
    out = doctor._data_writer_fence({"managed_repos": [*entries, missing]})
    assert [item["hive"] for item in out] == rows
    assert sorted(calls) == sorted(e["prefix"] for e in entries)  # each once, never "gone"
    assert flight["peak"] == 2


def test_the_cutover_reads_are_refused_without_the_dolt_capabilities():
    """bh-3kl1k: ``unpublished_local`` (C1, R1) reaches Dolt only through ``DoltHistory`` and
    ``DoltMerge``; the port's fake fence has neither."""
    from beadhive_hq_storage import CapabilityUnsupported, InMemoryHiveFence
    from beadhive_hq_storage.contract import ManualClock

    class Fake(InMemoryHiveFence):
        remote, branch = "origin", "main"

        def fetch(self):
            pytest.fail("refused before any fetch")

    with pytest.raises(CapabilityUnsupported, match="DoltHistory"):
        fc.unpublished_local(Fake(ManualClock()))


# ---- C1's legacy-ref and placement refusals through the product cutover (bh-utvyj) ----------


class _MemRef:
    """``refs/bh/epoch`` as :class:`~beadhive.fence_cutover.LegacyRef`, in memory. A refusal
    must never stage or reserve it."""

    def __init__(self, fence: EpochFence | None = None):
        self.fence, self.writes = fence, []

    def read(self):
        return ("sha-" + str(self.fence.to_record()) if self.fence else ""), self.fence

    def stage(self, fence):  # pragma: no cover - a refusal never gets here
        self.writes.append(("stage", fence))
        return "staged"

    def reserve(self, fence, *, expected):  # pragma: no cover - a refusal never gets here
        self.writes.append(("reserve", fence))
        return "reserved"


class _Placement:
    """HQ placement as a :class:`~beadhive.fence_cutover.PlacementReader` over the port fake."""

    def __init__(self, store, prefix):
        self.store, self.prefix = store, prefix

    def read(self):
        return self.store.placements().read(self.prefix)


def test_c1_legacy_ref_and_placement_refusals_leave_the_hive_untouched():
    """The C1 refusals that read only the legacy carriers, on the PRODUCT cutover over the HQ
    storage port's fakes: an unattested run, a hive never adopted, an incomplete legacy adopt
    (``placement_ahead``) and a non-holder are refused before anything is staged, reserved,
    synced or committed. (The unpublished-work refusal needs the Dolt-only capabilities and
    stays in ``tests/test_fence_cutover_int.py``.)"""
    from beadhive_hq_storage import InMemoryHiveFence, InMemoryHqStorage, RecordKind
    from harness.clock import FakeClock

    clock = FakeClock()
    node = InMemoryHiveFence(clock, writer=None)  # a legacy hive: no bh_writer on the remote
    head = node.remote_head()
    live = 221

    def cutover(ref, placement, *, attest=True):
        return fc.cutover(node, placement, ref, prefix="fx", host_id="a", others_published=attest)

    def placed(frame, epoch):
        store = InMemoryHqStorage(clock)
        store.provision(RecordKind.PLACEMENT, "fx", {"frame": frame, "epoch": epoch})
        return _Placement(store, "fx")

    refs = []
    ref = _MemRef(EpochFence(live, "a"))
    refs.append(ref)
    with pytest.raises(fc.CutoverRefused, match="--others-published"):
        cutover(ref, placed("a", live), attest=False)
    ref = _MemRef(None)
    refs.append(ref)
    with pytest.raises(fc.CutoverRefused, match="never been adopted.*bh host lease adopt"):
        cutover(ref, _Placement(InMemoryHqStorage(clock), "fx"))
    ref = _MemRef(EpochFence(live, "a"))
    refs.append(ref)
    with pytest.raises(fc.CutoverRefused, match="placement_ahead.*bh host lease adopt"):
        cutover(ref, placed("a", live + 1))  # an incomplete legacy adopt
    ref = _MemRef(EpochFence(live, "b"))
    refs.append(ref)
    with pytest.raises(fc.CutoverRefused, match="only the current holder"):
        cutover(ref, placed("b", live))

    assert node.remote_head() == head and node.local_head() == head
    assert node.remote_writer() is None
    assert all(r.writes == [] for r in refs)


# ---- repair (bh-h4a82k.10): re-install the guard on the writer of a cut-over hive -----------
#
# The bead's outcome table, on a node stand-in: rows 1-6 and 8 here, the "fence cutover is not
# the path" half of row 7 below and in the runbook test. The same rows on real Dolt, and rows
# 2-5 on a v66 store the bd 1.4.0 test binary migrated, are in tests/test_fence_v74_int.py.

V74 = fs.GUARDED_IF_PRESENT
V66_FULL = frozenset(fs.trigger_names())  # the 44
V74_FULL = frozenset(fs.trigger_names(V74))  # the 56


class _RepairNode:
    """Duck-typed :class:`~beadhive.fence_data.FenceNode` for :func:`fence_cutover.repair`:
    the reads it makes, an install that fills the schema's trigger set, and a tripwire on every
    remote or reset operation (a repair never fetches, resets, seeds or pushes)."""

    def __init__(self, *, writer=("w", 7), ident=("w", "replica"), present=V66_FULL, v74=False):
        self.writer_row = WriterRow(*writer) if writer else None
        self.ident_row = ident
        self.present = frozenset(present)
        self.tables = frozenset(V74) if v74 else frozenset()
        self.installs: list[tuple] = []
        self.fail_reads: Exception | None = None
        self.fail_install: Exception | None = None

    def _read(self):
        if self.fail_reads is not None:
            raise self.fail_reads

    def writer(self):
        self._read()
        return self.writer_row

    def ident(self):
        self._read()
        return self.ident_row

    def guard_report(self):
        from beadhive.fence_data import GuardReport

        self._read()
        return GuardReport(present=self.present, procedure=True, tables=self.tables)

    def install(self, writer, epoch, *, message, **_kw):
        from beadhive.fence_data import InstallReport

        self.installs.append((writer, epoch, message))
        if self.fail_install is not None:
            raise self.fail_install
        self.present = frozenset(fs.trigger_names(self.tables))
        return InstallReport(
            seeded=False, committed=True, writer=self.writer_row, guard=self.guard_report()
        )

    def capability(self, kind):
        class _History:
            def head(self, rev):
                return "c" * 32

        return _History()

    def __getattr__(self, name):  # fetch, sync_to_remote, reset_hard, push, provision_ident, ...
        raise AssertionError(f"repair must not call node.{name}")


def test_repair_row1_a_complete_v66_writer_is_an_idempotent_no_op():
    node = _RepairNode()
    out = fc.repair(node, prefix="bh", host_id="w")
    assert out.already and not out.committed and node.installs == []
    assert (out.after.count, out.after.expected_count, out.after.complete) == (44, 44, True)


def test_repair_row2_a_migrated_writer_goes_from_44_to_56_without_moving_the_writer():
    node = _RepairNode(v74=True)
    assert (node.guard_report().count, node.guard_report().expected_count) == (44, 56)
    out = fc.repair(node, prefix="bh", host_id="w")
    assert node.installs == [("w", 7, fc.REPAIR_COMMIT_MESSAGE)]
    assert not out.already and out.committed and out.commit == "c" * 32
    assert (out.before.count, out.after.count, out.after.complete) == (44, 56, True)
    assert node.present == V74_FULL
    d = out.as_dict()
    assert (d["trigger_count_before"], d["trigger_count"], d["trigger_expected"]) == (44, 56, 56)
    assert (d["writer"], d["epoch"], d["complete"]) == ("w", 7, True)
    assert len(d["missing_before"]) == 12


def test_repair_row3_a_complete_v74_writer_is_an_idempotent_no_op():
    node = _RepairNode(present=V74_FULL, v74=True)
    out = fc.repair(node, prefix="bh", host_id="w")
    assert out.already and node.installs == [] and out.after.count == 56


@pytest.mark.parametrize("present", [V66_FULL, V74_FULL], ids=["row4-44of56", "row5-56of56"])
@pytest.mark.parametrize(
    ("host_id", "ident", "match"),
    [
        (
            "o",
            ("o", "replica"),
            "only the writer repairs the guard: bh_writer names w@7, this frame is o",
        ),
        ("", ("o", "replica"), "this frame is \\?"),
        ("w", ("o", "replica"), "bh_local_ident names o, not the bh_writer w@7"),
        ("w", None, "names nothing \\(unprovisioned\\)"),
    ],
    ids=["replica", "no-host-identity", "foreign-ident", "no-ident"],
)
def test_repair_rows4_5_a_non_writer_is_refused_and_nothing_changes(host_id, ident, match, present):
    node = _RepairNode(ident=ident, present=present, v74=True)
    with pytest.raises(fc.CutoverRefused, match=match) as info:
        fc.repair(node, prefix="bh", host_id=host_id)
    assert node.installs == [] and node.present == present
    if host_id != "w":
        assert "bh hive fence repair bh` on w" in str(info.value)
    assert "Nothing was changed" in str(info.value)


def test_repair_row6_a_hive_that_is_not_cut_over_points_at_the_cutover():
    node = _RepairNode(writer=None, ident=None, present=frozenset())
    with pytest.raises(fc.CutoverRefused, match="not cut over") as info:
        fc.repair(node, prefix="bh", host_id="w")
    assert "bh hive fence cutover bh" in str(info.value) and node.installs == []


def test_repair_row8_an_unreadable_store_is_a_clear_refusal_with_nothing_changed():
    from beadhive.fence_data import SqlFailed

    node = _RepairNode(v74=True)
    node.fail_reads = SqlFailed("bd sql in /x: dial tcp 127.0.0.1:1: connection refused")
    with pytest.raises(
        fc.CutoverRefused,
        match="cannot read this node's fence data .*connection refused.*nothing was changed",
    ):
        fc.repair(node, prefix="bh", host_id="w")
    assert node.installs == []


def test_repair_a_failed_reinstall_says_to_re_run_the_repair():
    from beadhive.fence_data import GuardIncomplete

    node = _RepairNode(v74=True)
    node.fail_install = GuardIncomplete("refusing to act as writer: 50 of 56 bh_* triggers")
    with pytest.raises(
        fc.CutoverFailed, match="did not complete.*re-run `bh hive fence repair bh`"
    ):
        fc.repair(node, prefix="bh", host_id="w")


# ---- repair through the hidden verb -------------------------------------------------------


_VERB_ENV = {"COLUMNS": "200", "BH_SKIP_SETUP_CHECK": "1", "NO_COLOR": "1"}


@pytest.fixture
def repair_verb(monkeypatch, tmp_path):
    """``bh hive fence repair bh`` against one :class:`_RepairNode`, this frame ``w``."""
    from beadhive import cli, hive_fence_cli, host_cli

    box: dict = {"node": _RepairNode(v74=True)}
    monkeypatch.setattr(cli.registry, "resolve_hive", lambda cfg, h: {"prefix": h})
    monkeypatch.setattr(cli.registry, "hive_dir", lambda e: tmp_path)
    monkeypatch.setattr(cli.config, "load", lambda *a, **k: {})
    monkeypatch.setattr(hive_fence_cli, "_context", lambda prefix, hive_dir: box["node"])
    monkeypatch.setattr(host_cli, "_require_host_id", lambda: box.get("host", "w"))

    def invoke(*args):
        from typer.testing import CliRunner

        from beadhive.cli import app

        return CliRunner().invoke(app, ["hive", "fence", "repair", "bh", *args], env=_VERB_ENV)

    box["invoke"] = invoke
    return box


def test_the_repair_verb_reinstalls_on_the_writer_then_is_a_no_op(repair_verb):
    res = repair_verb["invoke"]()
    assert res.exit_code == 0, res.output
    assert "re-installed the write guard on the writer (w@7) — 44 -> 56 of 56" in res.output
    assert "(local; not pushed)" in res.output
    again = repair_verb["invoke"]("--json")
    assert again.exit_code == 0, again.output
    d = json.loads(again.output)
    assert d["already"] and (d["trigger_count"], d["trigger_expected"]) == (56, 56)
    assert len(repair_verb["node"].installs) == 1


def test_the_repair_verb_exits_1_for_a_replica_and_a_hive_that_is_not_cut_over(repair_verb):
    repair_verb["host"] = "o"
    replica = repair_verb["invoke"]()
    assert replica.exit_code == 1 and "only the writer repairs the guard" in replica.output
    repair_verb["host"] = "w"
    repair_verb["node"] = _RepairNode(writer=None, ident=None, present=frozenset())
    legacy = repair_verb["invoke"]()
    assert legacy.exit_code == 1 and "bh hive fence cutover bh" in legacy.output


def test_the_repair_verb_exits_1_when_no_store_can_be_opened(tmp_path, monkeypatch, capsys):
    """Row 8 on the real lookup: a hive directory with no store this host can open."""
    import typer

    from beadhive import hive_fence_cli, host_cli

    monkeypatch.setattr(host_cli, "_require_host_id", lambda: "w")
    with pytest.raises(typer.Exit) as info:
        hive_fence_cli.impl_repair("bh", tmp_path, as_json=False)
    assert info.value.exit_code == 1
    assert "no local Dolt store this verb can open" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []  # nothing created


@pytest.mark.reads_repo(paths=["docs/UPGRADING.md", "docs/design/hive-writer-cutover-runbook.md"])
def test_row7_the_migration_runbook_names_the_repair_not_the_cutover():
    """The post-migrate step names ``bh hive fence repair`` and keeps telling operators not to
    use the cutover; the stale "no verb exists yet" sentence is gone."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = (root / "docs" / "UPGRADING.md").read_text()
    start = text.index("4. **Verify each database**")
    step = text[start : text.index("5. **Publish the migrated schema**", start)]
    assert "bh hive fence repair <hive>" in step
    assert "Do **not** use\n   `bh hive fence cutover` for this" in step
    assert "no `bh` verb re-runs it" not in text
    runbook = (root / "docs" / "design" / "hive-writer-cutover-runbook.md").read_text()
    assert "| `bh hive fence repair <hive> [--json]` |" in runbook
