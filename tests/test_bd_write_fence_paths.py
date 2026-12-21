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

pytestmark = pytest.mark.reads_host(kinds=["proc", "git-global"])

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


# ---- a bd global flag cannot turn a write into a read (bh-phghi review) --------------------
# bd's value-taking global flags CONSUME the next token, so `bd --mem-profile show update tt-1`
# is an `update` (profile written to a file named `show`). Each spelling below hid the write
# verb behind a read verb taken as the flag's value, or behind a flag the guard did not know.

BYPASSES = [
    ["--mem-profile", "show", "update", "tt-1", "--status", "closed"],
    ["--mem-profile=heap", "update", "tt-1"],  # = form carries its value inline
    ["--database", "list", "close", "tt-1"],
    ["--database=x", "--db", "show", "update", "tt-1"],
    ["--directory", "show", "update", "tt-1"],
    ["--dolt-auto-commit", "list", "update", "tt-1"],
    ["--actor", "show", "update", "tt-1"],
    ["-C", "show", "update", "tt-1"],
    ["-qC", "show", "update", "tt-1"],  # shorthand cluster ending in a value shorthand
    ["-vqC", "show", "close", "tt-1"],
    ["-qC", "/hive", "show", "tt-1"],  # cobra and pflag disagree on the verb: fail closed
    ["--mem-profile", "list", "create", "x", "--parent", "tt-1"],
    ["--actor", "show", "comments", "add", "tt-1", "hi"],
    ["--some-future-flag", "show", "update", "tt-1"],  # unknown leading flag: fail closed
    ["--", "show", "update", "tt-1"],
    ["-Z", "show", "update", "tt-1"],
    ["-qZ", "show"],
    ["dep", "-b", "tt-1", "tt-2"],  # `dep -b` is the `dep add` shorthand
    ["dep", "--blocks=tt-1", "list", "tt-2"],
    ["comments", "--local-time", "add", "tt-1", "hi"],
    ["", "update", "tt-1"],  # cobra skips an empty token when it finds the verb: fail closed
    [" ", "show", "tt-1"],  # whitespace-only, even before a read
    ["--actor", "ops/a", "", "close", "tt-1"],
    ["--json", "\t", "-C", "/hive", "list"],
]


@pytest.mark.parametrize("args", BYPASSES, ids=[" ".join(a) for a in BYPASSES])
def test_a_global_flag_cannot_hide_a_write_from_the_fence(args, non_writer, tmp_path):
    assert guard.is_bd_write(args) or guard.is_intake_create(args)
    assert guard.PRIMARY_REFUSAL_MARKER in guard.bd_write_refusal(args, tmp_path / "hive", cfg={})
    assert _passthrough(args, tmp_path) == 1
    assert non_writer == [], "bd ran despite the writer fence"


GLOBAL_FLAG_READS = [
    ["--json", "show", "tt-1"],
    ["--json=true", "list"],
    ["-q", "list"],
    ["-qv", "show", "tt-1"],
    ["-V"],
    ["--help"],
    ["--no-color", "--quiet", "--readonly", "--sandbox", "--global", "list"],
    ["--ignore-schema-skew", "--cpu-profile", "--verbose", "ready"],
    ["--actor", "ops/a", "show", "tt-1"],
    ["--actor=ops/a", "list"],
    ["--db", "/tmp/x.db", "--database", "beads", "show", "tt-1"],
    ["--mem-profile", "/tmp/heap", "--dolt-auto-commit=off", "list"],
    ["-C", "/hive", "show", "tt-1"],
    ["-C/hive", "show", "tt-1"],
    ["-C=/hive", "list"],
    ["-qC/hive", "list"],
    ["comments", "--local-time", "tt-1"],
    ["dep", "--json", "list", "tt-1"],
    ["dep", "--no-cycle-check", "tree", "tt-1"],
    ["dolt", "--actor", "ops/a", "pull"],
]


@pytest.mark.parametrize("args", GLOBAL_FLAG_READS, ids=[" ".join(a) for a in GLOBAL_FLAG_READS])
def test_known_global_flags_on_a_read_are_never_fenced(args, non_writer, tmp_path):
    assert not guard.is_bd_write(args)
    assert guard.bd_write_refusal(args, tmp_path / "hive", cfg={}) == ""


@pytest.mark.parametrize(
    ("args", "verb"),
    [
        (["--mem-profile", "show", "update"], "update"),
        (["--mem-profile=show", "update"], "update"),
        (["-C/x", "list"], "list"),
        (["-qCdir", "list"], "list"),
        (["-q=true", "list"], "list"),
        (["--json", "--json"], ""),
        ([], ""),
        (["--bogus", "list"], guard.UNPARSED_VERB),
        (["-", "list"], guard.UNPARSED_VERB),
        (["", "list"], guard.UNPARSED_VERB),
        ([" ", "update"], guard.UNPARSED_VERB),
        (["--actor", "x", "", "update"], guard.UNPARSED_VERB),
        (["--actor", "", "list"], "list"),
    ],
)
def test_bd_verb_skips_exactly_bds_global_flags(args, verb):
    assert guard.bd_verb(args) == verb


def test_the_flag_sets_match_the_pinned_bd_help():
    """The sets are bd 1.3.0's `bd --help` "Flags:" block (the floor, :mod:`bd_floor`)."""
    assert guard.BD_GLOBAL_VALUE_FLAGS == {
        "--actor",
        "--database",
        "--db",
        "--directory",
        "--dolt-auto-commit",
        "--mem-profile",
    }
    assert guard.BD_GLOBAL_BOOL_FLAGS == {
        "--cpu-profile",
        "--global",
        "--help",
        "--ignore-schema-skew",
        "--json",
        "--no-color",
        "--quiet",
        "--readonly",
        "--sandbox",
        "--verbose",
        "--version",
    }


@pytest.mark.parametrize(
    "args",
    [
        ["dolt", "--actor", "ops/a", "push", "--force"],
        ["--actor", "dolt", "dolt", "push", "-f"],
        ["vc", "--db=x", "merge", "main"],
        ["dolt", "", "push", "--force"],  # cobra skips an empty token finding the subcommand
        ["", "dolt", "push", "-f"],
    ],
)
def test_a_global_flag_value_cannot_hide_a_break_glass_form(args):
    assert guard.break_glass_form(args)


@pytest.mark.parametrize(
    ("args", "publish", "write"),
    [
        (["dolt", "", "push"], True, True),
        (["", "dolt", "push"], True, True),
        (["dolt", "", "pull"], False, False),  # a store sync, as `dolt pull` is
        # cobra does not skip whitespace, so no `push` runs, but the one publish matcher
        # (shared with the passthrough's push lock, bh-s2vdum) fails closed on it
        (["dolt", " ", "push"], True, True),
    ],
)
def test_an_empty_token_cannot_hide_a_store_publish(args, publish, write):
    """bh-j4u24p: cobra skips an empty token finding the subcommand, so `dolt '' push` pushes."""
    assert guard.is_store_publish(args) is publish
    assert guard.is_bd_write(args) is write


@pytest.mark.parametrize(
    "args",
    [
        ["github", "--actor", "ops/a", "push", "--issues", "a,b"],
        ["--actor", "x", "github", "sync"],
        ["--bogus", "x", "github", "push", "--issues", "a"],
        ["github", "", "push", "--issues", "a,b"],
        ["", "github", "sync"],
    ],
)
def test_a_global_flag_cannot_hide_a_github_publish(args):
    assert guard.publish_refusal(args, "dev/a") is not None
    assert guard.publish_refusal(args, "contrib/a") is not None
    assert guard.public_store_github_refusal(args) is not None


@pytest.mark.parametrize(
    "args",
    [
        ["--mem-profile", "show", "create", "x"],
        ["--bogus", "show"],
        ["-qC", "list", "update", "tt-1"],
        ["", "create", "x"],
        ["--json", " ", "update", "tt-1"],
    ],
)
def test_a_global_flag_cannot_smuggle_a_write_past_the_hub_guard(args):
    with pytest.raises(typer.Exit):
        guard.guard_hub(args)


@pytest.mark.parametrize(
    "args",
    [
        ["-qC", "/hive", "mol", "squash", "x-wisp-1"],
        ["--mem-profile=f", "mol", "squash", "x-wisp-1"],
        ["--bogus", "value", "mol", "squash", "x-wisp-1"],
        ["--directory", "squash", "mol", "wisp", "gc", "--closed"],
        ["", "mol", "squash", "x-wisp-1"],
        ["mol", "", "squash", "x-wisp-1"],
        ["mol", "wisp", "", "gc", "--closed"],
    ],
)
def test_a_global_flag_cannot_hide_a_wisp_cleanup(args):
    assert bd_mod._is_guarded_wisp_cleanup(args)
