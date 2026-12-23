"""`bh doctor` warnings section: store and subprocess cost on a planted hive (bh-uk7zw2).

The planted hive is the `hive` fixture's real git checkout with a faked `bd` holding N beads, two
safety refs (one resolving, one orphaned) and a cut-over writer fence behind a counting fake
engine. Every assertion counts calls or compares section output; none depends on elapsed time.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from beadhive import config, doctor, fence_data, fence_orphan, host_adopt
from beadhive import fence_cutover as fc
from beadhive.fence_audit import FenceAudit
from beadhive.host_lease_contracts import HostLease
from beadhive.writer_adopt import WriterRow
from test_work import (  # noqa: F401 — fixtures resolved by name
    _git,
    fake_build_verifier,
    fakebd,
    hive,
)

pytestmark = [
    pytest.mark.usefixtures("fake_build_verifier"),
    pytest.mark.reads_host(kinds=["proc", "git-global"]),
]

SESSION = "20261215T000000Z"
#: The planted hive's own lines, in order, as the pre-bh-uk7zw2 section rendered them (one
#: prefix per line: the full texts belong to the checks that word them).
HIVE_LINES = (
    "hive 'mr': atomic epoch-fence posture is UNENFORCEABLE",
    "hive 'mr': adopt incomplete (placement_ahead) — placement names frame-b@8 but bh_writer "
    "names frame-a@7.",
    "hive 'mr': writer fence — stale_marks: 2",
    "hive 'mr': writer fence — history_unanchored",
    "hive 'mr' has orphaned safety ref wt/bead/issue/mr-gone.refine-",
)
#: The lines that come from the writer-fence probe.
FENCE_PREFIXES = ("hive 'mr': writer fence — ", "hive 'mr': adopt incomplete")


def _hive_lines(warnings: list[str]) -> list[str]:
    return [w for w in warnings if w.startswith("hive 'mr'")]


class _Engine:
    """A cut-over hive's engine: counts the fetches and SQL reads doctor makes against it."""

    store = "planted"

    def __init__(self):
        self.fetches = 0
        self.queries = 0

    def fetch(self):
        self.fetches += 1

    def query(self, sql):
        self.queries += 1
        return [{"frame": "frame-a", "epoch": 7, "revision": ""}]


@pytest.fixture
def planted(hive, fakebd, monkeypatch):  # noqa: F811
    """The planted hive plus a `plant(n)` that seeds `n` beads; returns the counters."""
    engine = _Engine()
    node = fence_data.FenceNode(engine)
    lease = HostLease(
        host_id="frame-b",
        label="b",
        epoch=8,
        adopted_at="2026-12-01T00:00:00Z",
        expires_at="2999-01-01T00:00:00Z",
    )

    def status(n, *, prefix, placement=None, ref=None):
        n.fetch()  # the real audit fetches once, then reads AS OF the fetched head
        audit = FenceAudit(
            ref="origin/main",
            head="h" * 32,
            cut_over=True,
            writer_frame="frame-a",
            writer_epoch=7,
            live_epoch=7,
            stale_mark_count=2,
            placement_frame=None if placement is None else placement.frame,
            placement_epoch=None if placement is None else placement.epoch,
        )
        return fc.FenceStatus(prefix, cut_over=True, writer=WriterRow("frame-a", 7), audit=audit)

    monkeypatch.setattr(host_adopt, "fence_data_for", lambda prefix, path: node)
    monkeypatch.setattr(fc, "status", status)
    monkeypatch.setattr(fence_orphan, "list_orphans", lambda n, fetch=False: [])
    monkeypatch.setattr(doctor.guard, "primary_state", lambda **kw: ("mr", "frame-b", lease))
    # Host-wide sources read this machine (processes, PATH, signing keys), not the planted hive.
    for name in (
        "_missing_required_dep_warnings",
        "_bd_dolt_fix_warnings",
        "_devshell_only_warnings",
        "_orphaned_dolt_server_warnings",
        "_duplicate_bh_warnings",
        "_stale_process_warnings",
        "_adopted_unit_warnings",
    ):
        monkeypatch.setattr(doctor, name, lambda *a, **k: [])
    monkeypatch.setattr(doctor, "_disarmed_signing_gate_warnings", lambda cfg, hives: [])
    monkeypatch.setattr(doctor, "_wedged_push_lock_warnings", lambda cfg: [])
    monkeypatch.setattr(doctor.doctor_ram, "warnings", lambda data: [])
    doctor._fence_status_cache.clear()
    (hive.main / ".beads").mkdir(exist_ok=True)
    _git("branch", f"wt/bead/issue/mr-0.refine-{SESSION}", cwd=hive.main)
    _git("branch", f"wt/bead/issue/mr-gone.refine-{SESSION}", cwd=hive.main)

    spawned: list[list[str]] = []
    real_popen = subprocess.Popen.__init__

    def counting_popen(self, args, *a, **k):
        spawned.append([str(x) for x in (args if isinstance(args, list | tuple) else [args])])
        return real_popen(self, args, *a, **k)

    monkeypatch.setattr(subprocess.Popen, "__init__", counting_popen)

    def plant(n: int):
        fakebd.beads.clear()
        for i in range(n):
            fakebd.seed(f"mr-{i}")
        fakebd.calls.clear()
        spawned.clear()
        engine.fetches = engine.queries = 0
        doctor._fence_status_cache.clear()

    return SimpleNamespace(plant=plant, engine=engine, fakebd=fakebd, spawned=spawned)


def _cfg(skip=None) -> dict:
    cfg = dict(config.load())
    if skip is not None:
        cfg["doctor"] = {"skip_sections": skip}
    return cfg


def _cost(planted, n: int, skip=None, **collect) -> dict:
    """Store and subprocess counts for one `_collect` over a hive planted with `n` beads."""
    planted.plant(n)
    payload = doctor._collect(_cfg(skip), **collect)
    listed = [args for _actor, args in planted.fakebd.calls if args[:1] == ["list"]]
    return {
        "bd_calls": len(planted.fakebd.calls),
        "bd_list_rows_requested": sum(
            len(args[args.index("--id") + 1].split(",")) if "--id" in args else n for args in listed
        ),
        "subprocesses": len(planted.spawned),
        "fence_fetches": planted.engine.fetches,
        "fence_queries": planted.engine.queries,
        "warnings": payload["warnings"],
    }


@pytest.mark.parametrize(
    ("skip", "collect", "fetches"),
    [
        (None, {}, 1),  # default: both sections run and share one probe per hive
        (None, {"full": True}, 1),
        (None, {"sections": ["warnings"]}, 1),  # an explicit warnings run still probes once
        (["writer_fence"], {}, 0),  # a skipped writer_fence takes its findings out of warnings
    ],
    ids=["default", "full", "section-warnings", "skip-writer-fence"],
)
def test_store_and_subprocess_calls_do_not_grow_with_beads(planted, skip, collect, fetches):
    _cost(planted, 1, skip, **collect)  # warm the process-wide memos (tool versions, config)
    at_n, at_2n = _cost(planted, 50, skip, **collect), _cost(planted, 100, skip, **collect)

    assert {k: at_n[k] for k in at_n if k != "warnings"} == {
        k: at_2n[k] for k in at_2n if k != "warnings"
    }
    assert at_n["warnings"] == at_2n["warnings"]
    assert at_n["fence_fetches"] == fetches
    assert at_n["bd_list_rows_requested"] == 2  # the two safety refs' beads, never the hive


def test_warnings_output_matches_the_standalone_warning_source(planted):
    """Same lines whichever way the section runs: `--full` (probe shared with writer_fence),
    `--section warnings`, and `warning_messages` (the alerts source, which probes on its own)."""
    planted.plant(5)
    cfg = dict(config.load())
    standalone = doctor.warning_messages(cfg)
    planted.plant(5)
    full = doctor._collect(cfg, full=True)["warnings"]
    planted.plant(5)
    section = doctor._collect(cfg, sections=["warnings"])["warnings"]

    assert full == section == standalone
    lines = _hive_lines(full)
    assert len(lines) == len(HIVE_LINES)
    assert all(line.startswith(want) for line, want in zip(lines, HIVE_LINES, strict=True))


def test_default_warnings_include_the_fence_findings(planted):
    planted.plant(5)
    full = doctor._collect(_cfg(), full=True)["warnings"]
    planted.plant(5)
    payload = doctor._collect(_cfg())

    assert payload["skipped_sections"] == {}
    assert payload["warnings"] == full
    assert planted.engine.fetches == 1


def test_skipped_writer_fence_leaves_out_only_its_findings(planted):
    planted.plant(5)
    full = doctor._collect(_cfg(), full=True)["warnings"]
    planted.plant(5)
    payload = doctor._collect(_cfg(skip=["writer_fence"]))

    assert "warnings" not in payload["skipped_sections"]
    assert "writer_fence" in payload["skipped_sections"]
    assert "warnings" in payload["skipped_sections"]["writer_fence"]
    assert payload["warnings"] == [w for w in full if not w.startswith(FENCE_PREFIXES)]
    assert len(_hive_lines(payload["warnings"])) == len(HIVE_LINES) - 3


@pytest.mark.parametrize(
    "collect",
    [{}, {"full": True}, {"sections": ["warnings"]}, {"sections": ["writer_fence"]}],
    ids=["default", "full", "section-warnings", "section-writer-fence"],
)
def test_each_hive_is_fetched_once_per_report(planted, hive, monkeypatch, collect):  # noqa: F811
    """Three cut-over hives: whichever sections run, one report fetches each hive exactly once,
    and both sections still carry every hive's findings."""
    cfg = _cfg()
    first = cfg["managed_repos"][0]
    engines = {str(first["prefix"]): planted.engine}
    repos = list(cfg["managed_repos"])
    for i in (2, 3):
        repo, prefix = f"{first['repo']}{i}", f"{first['prefix']}{i}"
        dest = hive.main.parent / repo
        _git("clone", "-q", str(hive.main), str(dest), cwd=hive.root)
        (dest / ".beads").mkdir(exist_ok=True)
        repos.append({**first, "repo": repo, "prefix": prefix})
        engines[prefix] = _Engine()
    cfg["managed_repos"] = repos
    nodes = {prefix: fence_data.FenceNode(engine) for prefix, engine in engines.items()}
    monkeypatch.setattr(host_adopt, "fence_data_for", lambda prefix, path: nodes.get(prefix))
    planted.plant(5)
    for engine in engines.values():
        engine.fetches = 0

    payload = doctor._collect(cfg, **collect)

    assert {p: e.fetches for p, e in engines.items()} == dict.fromkeys(engines, 1)
    if "writer_fence" in payload and "writer_fence" not in payload["skipped_sections"]:
        assert [row["hive"] for row in payload["writer_fence"]] == list(engines)
    if "warnings" in payload and "warnings" not in payload["skipped_sections"]:
        for prefix in engines:
            want = f"hive '{prefix}': writer fence — stale_marks: 2"
            assert any(w.startswith(want) for w in payload["warnings"])
