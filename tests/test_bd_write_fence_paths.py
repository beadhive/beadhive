"""Every bd write path through bh applies the same writer fence (bh-phghi).

The report (bh-rcmie): from a non-writer host, `bh bd create --json <file>` created 8 beads
while `bh bd update` refused. `create --json` was classified on its OUTER argv — a parentless
"intake" create — although its payload carried `parent`, and the MCP `bd_create` tool reached
bd with no gate at all. The fence now sits in the one create core every path shares, a
parentless create is a write on a cut-over hive, and the read verbs that a subcommand or flag
turns into a write (`comments add`, `ready --claim`, `duplicates --auto-merge`) are writes.

One test per path, on three hives: a CUT-OVER hive whose local ``bh_writer`` names another
frame (refused, bd never runs), the same hive with THIS frame as writer (allowed), and a hive
with no fence at all (allowed, unchanged). A legacy lease-gated hive keeps the bh-lkbas intake
tier for a genuinely parentless create, but not for a parented one hidden in a payload. Reads
are allowed everywhere. bd itself is never executed: ``bd._run`` records the argv.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import types

import pytest
import typer

from beadhive import bd as bd_mod
from beadhive import fence_data_port, gitref, guard, host, host_lease, registry, work_reads
from beadhive.writer_adopt import WriterRow

PREFIX = "tt"
THIS = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
T0 = 1_800_000_000.0


class _Res:
    returncode = 0
    stdout = ""
    stderr = ""


@pytest.fixture
def ran(monkeypatch, tmp_path):
    """Record every argv bd would be exec'd with; make create's label gate deterministic."""
    calls: list[list[str]] = []

    def fake_run(cmd, *a, **kw):
        calls.append(list(cmd))
        return _Res()

    monkeypatch.setattr(bd_mod, "_run", fake_run)
    monkeypatch.setattr(bd_mod, "new_bead_problems", lambda *a, **k: [])
    monkeypatch.setattr(bd_mod, "triplet_label_args", lambda cwd: [])
    monkeypatch.setattr(guard, "_holder_status", lambda *_a: "")  # no HQ read in these tests
    monkeypatch.setattr(host, "host_id", lambda: THIS)
    entry = {"provider": "github", "org": "o", "repo": "r", "prefix": PREFIX}
    monkeypatch.setattr(registry, "hive_dir_for", lambda _cfg, _hive="": tmp_path / "hive")
    monkeypatch.setattr(registry, "entry_for_dir", lambda _cfg, _dir: entry)
    return calls


class _Fence:
    def __init__(self, frame):
        self.row = WriterRow(frame, 4, "r")

    def writer(self):
        return self.row


def _cut_over(monkeypatch, writer):
    monkeypatch.setattr(fence_data_port, "_fence_data_resolver", lambda _p, _d: _Fence(writer))


@pytest.fixture
def non_writer(ran, monkeypatch):
    _cut_over(monkeypatch, OTHER)
    return ran


@pytest.fixture
def writer(ran, monkeypatch):
    _cut_over(monkeypatch, THIS)
    return ran


@pytest.fixture
def unfenced(ran, monkeypatch, tmp_path):
    """No in-data fence adapter and no host lease anywhere: a single-host hive."""
    monkeypatch.setattr(fence_data_port, "_fence_data_resolver", lambda _p, _d: None)
    monkeypatch.setenv("BH_HQ", str(tmp_path / "no-hq"))
    return ran


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)


@pytest.fixture
def leased_elsewhere(ran, monkeypatch, tmp_path):
    """A legacy (not cut-over) hive whose cached host lease names another host."""
    monkeypatch.setattr(fence_data_port, "_fence_data_resolver", lambda _p, _d: None)
    hq = tmp_path / "hq"
    hq.mkdir()
    _git(["init", "-q"], hq)
    monkeypatch.setenv("BH_HQ", str(hq))
    lease = host_lease.HostLease(
        host_id=OTHER,
        label="desk",
        epoch=1,
        adopted_at=host_lease.now_stamp(T0),
        expires_at=host_lease.now_stamp(T0 + 600),
    )
    gitref.set_local(
        host_lease.lease_ref(PREFIX), gitref.write_object(lease.to_record(), cwd=hq), cwd=hq
    )
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    return ran


def _payload(tmp_path, *, parent=None):
    item = {"title": "from a payload", "type": "bug"}
    if parent:
        item["parent"] = parent
    path = tmp_path / "payload.json"
    path.write_text(json.dumps([item]))
    return str(path)


def _passthrough(args, tmp_path):
    return bd_mod._run_one(args, tmp_path / "hive", {})


def _mcp_create(tmp_path, *, parent=None):
    pytest.importorskip("fastmcp")
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from beadhive import mcp as mcp_mod

    item = {"title": "over mcp", "type": "bug"}
    if parent:
        item["parent"] = parent

    async def call():
        async with Client(mcp_mod.build_server()) as client:
            return await client.call_tool("bd_create", {"issues": [item]})

    try:
        asyncio.run(call())
    except ToolError as exc:
        return str(exc)
    return ""


def _work_ready(args):
    ctx = types.SimpleNamespace(args=list(args))
    work_reads.ready(ctx)


# The write paths, each as (id, a callable that runs it and returns its exit code).
WRITES = {
    "create": lambda tmp: _passthrough(["create", "a bug", "--type", "bug"], tmp),
    "create-parent": lambda tmp: _passthrough(["create", "child", "--parent", "tt-1"], tmp),
    "create-json": lambda tmp: _passthrough(["create", "--json", _payload(tmp)], tmp),
    "create-json-parent": lambda tmp: _passthrough(
        ["create", "--json", _payload(tmp, parent="tt-1")], tmp
    ),
    "update": lambda tmp: _passthrough(["update", "tt-1", "--status", "in_progress"], tmp),
    "close": lambda tmp: _passthrough(["close", "tt-1"], tmp),
    "comments-add": lambda tmp: _passthrough(["comments", "add", "tt-1", "note"], tmp),
    "ready-claim": lambda tmp: _passthrough(["ready", "--claim"], tmp),
    "duplicates-auto-merge": lambda tmp: _passthrough(["duplicates", "--auto-merge"], tmp),
    "mcp-bd_create": lambda tmp: 1 if _mcp_create(tmp) else 0,
    "mcp-bd_create-parent": lambda tmp: 1 if _mcp_create(tmp, parent="tt-1") else 0,
}


@pytest.mark.parametrize("path", list(WRITES))
def test_every_write_path_is_refused_on_a_cut_over_hive_for_a_non_writer(
    path, non_writer, tmp_path, capsys
):
    assert WRITES[path](tmp_path) == 1
    assert non_writer == [], f"{path}: bd ran despite the writer fence"
    out = capsys.readouterr()
    if not path.startswith("mcp"):
        assert guard.PRIMARY_REFUSAL_MARKER in out.err


def test_the_mcp_refusal_is_the_writer_fences_own_text(non_writer, tmp_path):
    assert guard.PRIMARY_REFUSAL_MARKER in _mcp_create(tmp_path)
    assert non_writer == []


def test_bh_work_ready_claim_is_refused_on_a_cut_over_hive_for_a_non_writer(non_writer, capsys):
    with pytest.raises(typer.Exit) as excinfo:
        _work_ready(["--claim"])
    assert excinfo.value.exit_code == 1
    assert guard.PRIMARY_REFUSAL_MARKER in capsys.readouterr().err
    assert non_writer == []


@pytest.mark.parametrize("path", list(WRITES))
def test_every_write_path_runs_for_the_writer_frame(path, writer, tmp_path):
    assert WRITES[path](tmp_path) == 0
    assert writer, f"{path}: the writer frame was refused"


@pytest.mark.parametrize("path", list(WRITES))
def test_every_write_path_runs_unchanged_on_an_unfenced_hive(path, unfenced, tmp_path):
    assert WRITES[path](tmp_path) == 0
    assert unfenced


READS = [
    ["show", "tt-1"],
    ["list"],
    ["ready"],
    ["ready", "--json"],
    ["comments", "tt-1"],
    ["duplicates", "--dry-run"],
    ["dep", "list", "tt-1"],
    ["dolt", "pull"],
]


@pytest.mark.parametrize("args", READS, ids=[" ".join(a) for a in READS])
def test_reads_are_never_fenced_even_for_a_non_writer(args, non_writer, tmp_path):
    assert guard.bd_write_refusal(args, tmp_path / "hive", cfg={}) == ""
    assert _passthrough(args, tmp_path) == 0 and non_writer


@pytest.mark.parametrize(
    "path", ["create-parent", "create-json-parent", "mcp-bd_create-parent", "update", "close"]
)
def test_a_collidable_write_is_refused_on_a_legacy_hive_leased_elsewhere(
    path, leased_elsewhere, tmp_path
):
    assert WRITES[path](tmp_path) == 1
    assert leased_elsewhere == [], f"{path}: bd ran despite another host's lease"


@pytest.mark.parametrize("path", ["create", "create-json", "mcp-bd_create"])
def test_a_parentless_create_keeps_the_intake_tier_on_a_legacy_hive(
    path, leased_elsewhere, tmp_path
):
    """bh-lkbas: a random top-level id cannot collide across hosts, so filing needs no lease on
    the lease model — on every create path alike."""
    assert WRITES[path](tmp_path) == 0
    assert leased_elsewhere
