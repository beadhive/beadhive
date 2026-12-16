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

Marked ``fence_canary``: these are condition-9 checks, re-run on every Dolt or bd pin bump.
"""

from __future__ import annotations

import fnmatch
import json
import shutil

import pytest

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
