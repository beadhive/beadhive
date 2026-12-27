"""The writer fence on bd 1.4's schema v74 versioned tables (bh-h4a82k.6).

bd 1.4's migration v66 -> v74 adds four versioned tables (``epoch_minted_addresses``,
``id_tombstones``, ``issue_versions``, ``store_epoch``); the fence guards them like the v66 ones,
but only on a store that has them (:data:`beadhive.fence_schema.GUARDED_IF_PRESENT`).

* Dolt CLI stand-ins (any Dolt): a v74 store installs 56 triggers, a non-writer is refused on
  every new table and the writer's writes there are stamped; a v66 store bd 1.4 migrates keeps
  its 44, is short until the install is re-run, and is complete after it.
* A real bd store, made by the ``bd`` on ``PATH``: every versioned table it has is classified
  (guarded, guarded-if-present or deliberately unguarded), so a table a future bd adds fails here
  until someone decides; and the guard follows the store's schema. On the pinned bd 1.3 (v66)
  the trigger set and count are exactly the 44 they were. Under ``just test-bd-next
  fence-canary`` the ``bd`` on ``PATH`` is the bd 1.4 test binary, the store is v74, and the
  test shows the writer's bd create / update / close / delete (with versioned history on, so
  bd writes ``issue_versions`` and ``store_epoch``) pass and are stamped, and a non-writer is
  refused on each new table while its reads still work.

* The repair path (bh-h4a82k.10, ``bh hive fence repair``): the bead's outcome table on a Dolt
  stand-in, and on a real v66 store made by the pinned bd and migrated to v74 by the bd 1.4.0
  test binary (44 -> 56 on the writer, which acts again; a non-writer refused before and after).

Marked ``fence_canary``: these are condition-9 checks, re-run on every Dolt or bd pin bump.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
from pathlib import Path

import pytest

from beadhive import fence_cutover as fc
from beadhive import fence_data as fd
from beadhive import fence_schema as fs
from harness import trigger_canary as tc
from harness.writer_fencing import BD_SERVER, Cluster
from test_fence_data_int import _node, _repo

pytestmark = [
    pytest.mark.integration,
    pytest.mark.fence_canary,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None, reason="bd/dolt not installed"
    ),
]

expect = tc.expect
WRITER, OTHER, EPOCH = "w", "o", 7
V74 = fs.GUARDED_IF_PRESENT

#: The four tables as bd 1.4.0 creates them (``SHOW CREATE TABLE``, CHECKs and keys trimmed).
V74_DDL = """
create table epoch_minted_addresses (address varchar(255) primary key,
  store_id varchar(255) not null, minted_id varchar(255) not null, minted_epoch int not null,
  minted_at datetime not null, carried_from varchar(255), gone_at_epoch int);
create table id_tombstones (id varchar(255) primary key, closed_at datetime not null);
create table issue_versions (issue_id varchar(255) not null, revision bigint not null,
  epoch int not null, durable_state longblob, change_at datetime(6) not null,
  attribution_status varchar(20) not null, primary key (issue_id, revision));
create table store_epoch (id tinyint(1) primary key default 1, epoch int not null default 1,
  bumped_at datetime, bumped_reason varchar(255));
"""

#: One write per v74 table that its NOT NULL columns accept (``{k}`` keeps keys distinct).
V74_INSERT = {
    "epoch_minted_addresses": "insert into epoch_minted_addresses (address, store_id, minted_id, "
    "minted_epoch, minted_at) values ('{k}-a', 'st', '{k}-1', 1, now())",
    "id_tombstones": "insert into id_tombstones (id, closed_at) values ('{k}-t', now())",
    "issue_versions": "insert into issue_versions (issue_id, revision, epoch, change_at, "
    "attribution_status) values ('{k}-i', 1, 1, now(6), 'claimed')",
    "store_epoch": "replace into store_epoch (id, epoch) values (1, {n})",
}

#: bd's own migration cursor: written by every bd that migrates, so never guarded.
BD_CURSOR = ("schema_migrations",)


def _marks(node: fd.FenceNode, table: str) -> int:
    rows = node.query(f"select count(*) n from bh_write_mark where tbl = {fs.quote(table)}")
    return int(rows[0]["n"])


def _stub_v74(tmp_path, name: str):
    repo = _repo(tmp_path, name)
    repo.ok("sql", stdin=V74_DDL)
    repo.ok("sql", "-q", "call dolt_commit('-Am', 'bd 1.4 schema v74 stand-in')")
    return repo


# =============================================================================================
# Dolt CLI stand-ins: the v74 install, refusal and the migrated-node re-install
# =============================================================================================


def test_a_v74_store_guards_the_four_new_tables(tmp_path):
    repo = _stub_v74(tmp_path, "v74")
    node = _node(repo)
    report = node.install(WRITER, EPOCH)
    expect(
        report.guard.tables == frozenset(V74) and report.guard.complete,
        "a v74 store's install guards the four v74 tables",
        report.guard.describe(),
    )
    assert report.guard.total == report.guard.expected_count == fs.trigger_count(V74) == 56
    inventory = {
        r["t"]: int(r["n"])
        for r in repo.rows(
            "select event_object_table t, count(*) n from information_schema.triggers "
            "where trigger_schema = database() group by event_object_table"
        )
    }
    want = {t: 3 for t in fs.guarded_tables(V74)} | {"bh_writer": 1, "bh_epoch_live": 1}
    assert inventory == want

    node.provision_ident(WRITER)
    problems = []
    for n, (table, stmt) in enumerate(V74_INSERT.items(), start=2):
        before = _marks(node, table)
        refusal = tc.refusal(repo.sql(stmt.format(k="w", n=n) + ";\n"))
        if refusal is not None:
            problems.append(f"writer {table}: refused ({refusal})")
        elif _marks(node, table) <= before:
            problems.append(f"writer {table}: accepted but not stamped")
    repo.ok("sql", stdin=fs.render_script(fs.ident_statements(OTHER)))
    for n, (table, stmt) in enumerate(V74_INSERT.items(), start=10):
        before = _marks(node, table)
        refusal = tc.refusal(repo.sql(stmt.format(k="o", n=n) + ";\n"))
        if refusal is None or fs.GUARD_REFUSAL not in refusal:
            problems.append(f"non-writer {table}: not refused ({refusal or 'accepted'})")
        if _marks(node, table) != before:
            problems.append(f"non-writer {table}: the refusal left a mark")
    for table in V74:  # each holds the writer's row, so a DELETE fires its trigger
        refusal = tc.refusal(repo.sql(f"delete from `{table}`;\n"))
        if refusal is None or fs.GUARD_REFUSAL not in refusal:
            problems.append(f"non-writer delete {table}: not refused ({refusal or 'accepted'})")
    expect(not problems, "the guard holds on every v74 table", "; ".join(problems))


def test_a_v66_node_bd_migrates_is_short_until_the_install_is_rerun(tmp_path):
    """bd 1.4 migrates a cut-over v66 store: its 44 triggers survive (bh-wu4iq3) but the four
    new tables arrive unguarded. The node must then refuse to act as writer until the install
    is re-run, which guards them without touching the fence's data."""
    repo = _repo(tmp_path, "mig")
    node = _node(repo)
    first = node.install(WRITER, EPOCH)
    expect(
        first.guard.total == fs.TRIGGER_COUNT == 44 and not first.guard.tables,
        "a v66 store keeps exactly the 44 triggers",
        first.guard.describe(),
    )
    assert set(first.guard.present) == set(fs.trigger_names())

    repo.ok("sql", stdin=V74_DDL)  # what migrations 0067-0074 add
    repo.ok("sql", "-q", "call dolt_commit('-Am', 'schema: apply migrations')")
    short = node.guard_report()
    assert (short.count, short.expected_count, short.complete) == (44, 56, False)
    with pytest.raises(fd.GuardIncomplete, match="44 of 56"):
        node.require_writer_ready()
    assert node.guard_conformance().missing == short.missing

    again = node.install("ignored", 99)
    assert not again.seeded and (again.writer.frame, again.writer.epoch) == (WRITER, EPOCH)
    assert again.guard.complete and again.guard.total == 56
    assert node.guard_conformance().missing == ()


# =============================================================================================
# A real bd store (bd on PATH): classification, and the guard following the store's schema
# =============================================================================================


def _ignored(name: str, patterns: list[str]) -> bool:
    """Whether a ``dolt_ignore`` pattern (``%`` any run, ``?`` one character) matches."""
    for pattern in patterns:
        glob = "".join("*" if c == "%" else "?" if c == "?" else f"[{c}]" for c in pattern)
        if fnmatch.fnmatchcase(name, glob):
            return True
    return False


def unclassified(tables: set[str], ignore_patterns: list[str]) -> list[str]:
    """Versioned tables in none of the fence's lists: every base table, less the
    ``dolt_ignore``'d ones (they never merge or push), bd's migration cursor and bh's own."""
    known = {*fs.GUARDED_TABLES, *fs.GUARDED_IF_PRESENT, *fs.UNGUARDED_BD_TABLES, *BD_CURSOR}
    return sorted(
        t
        for t in tables
        if t not in known and not t.startswith("bh_") and not _ignored(t, ignore_patterns)
    )


def test_the_classification_check_names_a_new_versioned_table():
    """The check below fails on a table bd adds that no list names, and on nothing else."""
    patterns = ["wisp_%", "events", "__temp__%"]
    base = {*fs.GUARDED_TABLES, "metadata", "schema_migrations", "bh_writer", "wisp_x", "events"}
    assert unclassified(base | set(V74), patterns) == []
    assert unclassified(base | {"issue_futures", "__temp__x"}, patterns) == ["issue_futures"]


@pytest.mark.dolt_server
def test_a_real_bd_store_is_classified_and_guarded_per_its_schema(tmp_path):
    with Cluster(tmp_path / "cluster", [("s", BD_SERVER)]) as cluster:
        s = cluster["s"]
        version = s.bd("--version").check().stdout.strip()
        node = fd.FenceNode(fd.BdServerEngine(s.hive, env=s.env))
        tables = {
            str(next(iter(r.values())))
            for r in node.query(
                "select table_name from information_schema.tables "
                "where table_schema = database() and table_type = 'BASE TABLE'"
            )
        }
        patterns = [
            str(r["pattern"])
            for r in node.query("select pattern, ignored from dolt_ignore")
            if str(r.get("ignored")).lower() in ("1", "true")
        ]
        missing = unclassified(tables, patterns)
        expect(
            not missing,
            "every versioned bd table is guarded, guarded-if-present or deliberately unguarded "
            "(fence_schema.GUARDED_TABLES / GUARDED_IF_PRESENT / UNGUARDED_BD_TABLES)",
            f"{version} has unclassified versioned tables {missing}",
        )
        assert set(fs.GUARDED_TABLES) <= tables, sorted(set(fs.GUARDED_TABLES) - tables)

        present = node.present_tables()
        expect(
            present in (frozenset(), frozenset(V74)),
            "a bd store has all four v74 tables or none",
            f"{version}: {sorted(present)}",
        )
        report = node.install(WRITER, cluster.hq.place("s").epoch)
        node.provision_ident(WRITER)
        assert report.guard.complete, report.guard.describe()
        if not present:
            # schema v66 (bd 1.3): the trigger set and count are exactly what they were.
            assert report.guard.present == frozenset(fs.trigger_names())
            assert report.guard.total == fs.TRIGGER_COUNT == 44
            return
        _v74_writer_and_non_writer(s, node, report)


def _v74_writer_and_non_writer(s, node: fd.FenceNode, report: fd.InstallReport) -> None:
    assert report.guard.present == frozenset(fs.trigger_names(V74))
    assert report.guard.total == fs.trigger_count(V74) == 56

    # The writer: bd's normal verbs, with versioned history on so bd writes the v74 tables.
    s.bd("config", "set", "versioned-history.enabled", "true").check()
    before = {t: _marks(node, t) for t in V74}
    made = [json.loads(s.create_issue(title).check().stdout)["id"] for title in ("v74-a", "v74-b")]
    s.bd("update", made[1], "--title", "v74-b2").check()
    s.bd("close", made[0], "--reason", "done").check()
    s.bd("delete", made[1], "--force").check()
    problems = []
    for table in V74:
        rows = int(node.query(f"select count(*) n from `{table}`")[0]["n"])
        stamped = _marks(node, table) - before[table]
        if rows and not stamped:
            problems.append(f"{table}: {rows} rows the writer's bd wrote, none stamped")
    for table in ("issue_versions", "store_epoch"):
        if _marks(node, table) == before[table]:
            problems.append(f"{table}: bd's versioned-history writes did not reach it")
    epochs = {int(r["e"]) for r in node.query("select distinct epoch e from bh_write_mark")}
    if epochs != {report.writer.epoch}:
        problems.append(f"marks not all at the writer's epoch: {sorted(epochs)}")

    # A non-writer: every v74 table refuses it, bd's reads still work, its create is refused.
    node.engine.execute(fs.ident_statements(OTHER))
    for n, (table, stmt) in enumerate(V74_INSERT.items(), start=10):
        before_mark = _marks(node, table)
        run = s.sql(stmt.format(k="nw", n=n))
        if run.ok or fs.GUARD_REFUSAL not in run.output:
            problems.append(f"non-writer {table}: not refused ({run.output.strip()[-160:]})")
        if _marks(node, table) != before_mark:
            problems.append(f"non-writer {table}: the refusal left a mark")
    for verb in (["list", "--json"], ["show", made[0], "--json"], ["versions", made[0]]):
        run = s.bd(*verb)
        if not run.ok:
            problems.append(f"non-writer read bd {verb[0]} failed: {run.output.strip()[-160:]}")
    run = s.create_issue("v74-non-writer")
    if run.ok or fs.GUARD_REFUSAL not in run.output:
        problems.append(f"non-writer bd create: not refused ({run.output.strip()[-160:]})")
    expect(
        not problems,
        "on a v74 store the writer's bd create/update/close/delete pass and are stamped, and a "
        "non-writer is refused on every v74 table",
        "; ".join(problems),
    )


# =============================================================================================
# The repair path (bh-h4a82k.10): `bh hive fence repair` on a migrated cut-over store
# =============================================================================================
#
# Rows of the bead's outcome table: 1 (v66, complete), 2 (v74, 44 of 56, writer), 3 (v74,
# complete, writer), 4 (v74, 44 of 56, non-writer), 5 (v74, complete, non-writer), 6 (not cut
# over). Row 7 (the cutover is not the path) and row 8 (unreachable store) are in
# tests/test_fence_cutover.py, with the stand-in rows on a node fake.


def _as(node: fd.FenceNode, frame: str) -> None:
    """Make this node's ``bh_local_ident`` name ``frame`` (the writer or a replica)."""
    node.engine.execute(fs.ident_statements(frame))


def _count(node: fd.FenceNode) -> tuple[int, int, bool]:
    report = node.guard_report()
    return report.count, report.expected_count, report.complete


def _refused_unchanged(node: fd.FenceNode, host_id: str, match: str) -> None:
    head, before = fc._head(node), node.guard_report()
    with pytest.raises(fc.CutoverRefused, match=match):
        fc.repair(node, prefix="fx", host_id=host_id)
    after = node.guard_report()
    assert (fc._head(node), after.present, after.procedure) == (head, before.present, True)


def _repaired(node: fd.FenceNode, epoch: int = EPOCH) -> fc.RepairOutcome:
    """Row 2: the writer goes from 44 of 56 to 56 in one commit, and may act as writer again."""
    assert _count(node) == (44, 56, False)
    with pytest.raises(fd.GuardIncomplete, match="44 of 56.*bh hive fence repair"):
        node.require_writer_ready()
    out = fc.repair(node, prefix="fx", host_id=WRITER)
    assert not out.already and out.committed and out.commit == fc._head(node)
    assert (out.before.count, out.after.count, out.after.total) == (44, 56, 56)
    assert node.require_writer_ready().complete
    assert node.guard_conformance().missing == ()
    assert (node.writer().frame, node.writer().epoch) == (WRITER, epoch)  # never re-seeded
    assert node.query("select message from dolt_log limit 1")[0]["message"] == (
        fc.REPAIR_COMMIT_MESSAGE
    )
    return out


def _idempotent(node: fd.FenceNode, expected: int) -> None:
    """Rows 1 and 3: a complete writer's repair writes nothing."""
    head = fc._head(node)
    out = fc.repair(node, prefix="fx", host_id=WRITER)
    assert out.already and not out.committed
    assert _count(node) == (expected, expected, True) and fc._head(node) == head


def test_repair_follows_the_outcome_table_on_a_dolt_stand_in(tmp_path):
    repo = _repo(tmp_path, "repair")
    node = _node(repo)
    # Row 6: not cut over — refused, pointing at the cutover, and nothing created.
    with pytest.raises(fc.CutoverRefused, match="not cut over.*bh hive fence cutover fx"):
        fc.repair(node, prefix="fx", host_id=WRITER)
    assert not node.is_cut_over() and node.guard_report().total == 0

    node.install(WRITER, EPOCH)
    node.provision_ident(WRITER)
    _idempotent(node, 44)  # row 1

    repo.ok("sql", stdin=V74_DDL)  # what bd 1.4's migrations 0067-0074 add
    repo.ok("sql", "-q", "call dolt_commit('-Am', 'schema: apply migrations')")
    _as(node, OTHER)  # row 4: a replica, and this frame's ident naming a replica
    _refused_unchanged(node, OTHER, "only the writer repairs the guard")
    _refused_unchanged(node, WRITER, "bh_local_ident names o, not the bh_writer w@7")
    assert _count(node) == (44, 56, False)

    _as(node, WRITER)
    _repaired(node)  # row 2
    before = _marks(node, "id_tombstones")
    accepted = repo.sql(V74_INSERT["id_tombstones"].format(k="w", n=0) + ";\n")
    assert tc.refusal(accepted) is None and _marks(node, "id_tombstones") == before + 1
    _idempotent(node, 56)  # row 3

    _as(node, OTHER)  # row 5: still refused, and still refused BY the guard on every v74 table
    _refused_unchanged(node, OTHER, "only the writer repairs the guard")
    for n, (table, stmt) in enumerate(V74_INSERT.items(), start=20):
        refusal = tc.refusal(repo.sql(stmt.format(k="nw", n=n) + ";\n"))
        assert refusal is not None and fs.GUARD_REFUSAL in refusal, (table, refusal)


def _bd_14() -> Path:
    """The bd 1.4.x TEST binary (``[tools.bd-test]``; never on PATH), or skip: ``BH_TEST_BD``,
    else its own prefix under ``BH_TEST_BD_PREFIX``, else under the ACCOUNT's home (the test
    process's ``HOME`` is a scratch directory), as ``just test-bd-next`` installs it."""
    import pwd

    from scripts import test_bd_next as lane

    environ = dict(os.environ)
    account = Path(pwd.getpwuid(os.getuid()).pw_dir)
    environ.setdefault("BH_TEST_BD_PREFIX", str(account / ".local" / "lib" / "beadhive"))
    try:
        binary = lane.resolve_binary(lane.manifest_tool(), environ)
    except lane.LaneError as exc:
        pytest.skip(f"no bd 1.4.x test binary: {str(exc).splitlines()[0]}")
    if not lane.version_matches(lane.bd_version(binary), lane.manifest_tool()["version"]):
        pytest.skip(f"{binary} is not bd {lane.manifest_tool()['version']}")
    return binary


def _test_bd_version() -> str:
    from scripts import test_bd_next as lane

    return lane.manifest_tool()["version"]


@pytest.mark.dolt_server
def test_repair_after_the_bd_1_4_test_binary_migrates_a_cut_over_v66_store(tmp_path):
    """Rows 1-6 on a REAL store: the pinned bd (v66) makes it and runs it cut over, then the
    bd 1.4.x test binary migrates it to v74 (``bd migrate schema --force``, the runbook's Phase 2
    step 3). The 44 triggers survive and the node is short (44 of 56); the repair brings the
    writer to 56, after which bd 1.4.0's own writes pass and are stamped; a non-writer is refused
    by the repair before and after, and by the guard on bd 1.4.0's create. Every bd call carries
    the frame's own store-owning environment (its HOME, shared-server dir and port)."""
    bd14 = _bd_14()
    with Cluster(tmp_path / "cluster", [("s", BD_SERVER)]) as cluster:
        s = cluster["s"]
        node = fd.FenceNode(fd.BdServerEngine(s.hive, env=s.env))
        if node.present_tables():
            pytest.skip("the bd on PATH already makes a v74 store: no v66 store to migrate")

        # Row 6 on bd 1.3: not cut over.
        with pytest.raises(fc.CutoverRefused, match="not cut over.*bh hive fence cutover fx"):
            fc.repair(node, prefix="fx", host_id=WRITER)
        assert not node.is_cut_over()

        epoch = cluster.hq.place("s").epoch
        node.install(WRITER, epoch)
        node.provision_ident(WRITER)
        _idempotent(node, 44)  # row 1, bd 1.3

        # the 1.4.x test bd from here on, for frame and node: a one-entry shim first on PATH.
        shim = tmp_path / "bd-next"
        shim.mkdir()
        (shim / "bd").symlink_to(bd14)
        s.env["PATH"] = f"{shim}{os.pathsep}{s.env['PATH']}"
        version = f"bd version {_test_bd_version()} "
        assert s.bd("version").check().stdout.startswith(version)
        s.bd("migrate", "schema", "--force", "--json", timeout=300).check()
        version = s.query("select max(version) v from schema_migrations")[0]["v"]
        assert int(version) == 74, version
        node = fd.FenceNode(fd.BdServerEngine(s.hive, env=s.env))
        assert node.present_tables() == frozenset(V74)

        _as(node, OTHER)  # row 4
        _refused_unchanged(node, OTHER, "only the writer repairs the guard")
        assert _count(node) == (44, 56, False)

        _as(node, WRITER)
        _repaired(node, epoch)  # row 2
        before = _marks(node, "issues")
        made = s.create_issue("after the repair").check()
        issue = json.loads(made.stdout)["id"]
        s.bd("close", issue, "--reason", "done").check()
        assert _marks(node, "issues") > before  # the writer's bd 1.4.0 writes are stamped
        _idempotent(node, 56)  # row 3

        _as(node, OTHER)  # row 5
        _refused_unchanged(node, OTHER, "only the writer repairs the guard")
        refused = s.create_issue("a non-writer's write")
        assert not refused.ok and fs.GUARD_REFUSAL in refused.output, refused.output[-300:]
        assert s.bd("show", issue, "--json").ok  # reads still work
