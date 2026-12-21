"""The in-data epoch fence and write guard DDL — product version (bh-uz46l, P-M1).

ADR ``docs/design/hive-writer-partitioning-adr.md`` §2 and binding conditions 1–3 and 9. This is
the composed prototype (``tests/harness/composed_fence.py``, ``bh-jbb6r``) turned into product
DDL, statement for statement:

* **Fence tables** (``bh-vje85``), versioned on ``main``:

  - ``bh_writer (id = 1, frame, epoch, revision)`` — rewritten only by adopt;
  - ``bh_epoch_live (id PK, epoch UNIQUE)`` — a singleton (``bh-cvk70`` E12);
  - ``bh_write_mark (id uuid, epoch FK → bh_epoch_live.epoch, tbl)`` — at least one per
    guarded write (one per statement on Dolt 2.3, one per row on 2.7, ``bh-rvznw``), so a
    commit stamped by a retired epoch is a foreign-key violation, not a clean merge. Nothing
    reads the count as a write count: ``fence_audit`` counts marks NOT at the live epoch.

* **The write guard** (``bh-sieai``): the ``bh_guard_check()`` procedure plus 42 ``BEFORE``
  triggers on the 14 versioned bd tables in :data:`GUARDED_TABLES`, and 3 more on each table of
  :data:`GUARDED_IF_PRESENT` the store has (bd 1.4's schema v74 adds four, ``bh-h4a82k.6``).
  Each trigger inlines the mark insert and ``CALL`` is its LAST statement; the node identity is
  read from the ``dolt_ignore``'d ``bh_local_ident`` inside the procedure only.
* **Monotonic ``BEFORE UPDATE`` triggers** on ``bh_writer`` and ``bh_epoch_live``.

That is :func:`trigger_count` ``bh_*`` triggers for the tables a store has: :data:`TRIGGER_COUNT`
= 44 on a schema v66 store (bd 1.3), 56 on a v74 one (bd 1.4). The schema-dependent sets are
derived from the store's own tables (:data:`PRESENT_TABLES_QUERY`), never a second constant.
Every statement here is pinned by the F3 trigger-semantics canary
(``tests/test_fence_trigger_canary_int.py``): Dolt 2.3.5 skips statements after a ``CALL`` in a
trigger, drops procedure DML inside an explicit transaction, fails open on ``@user`` variables in
an ``IF``, and breaks a scalar subquery in ``VALUES`` — so fence reads go through DECLAREd locals
(``SELECT … INTO``), never ``@`` variables or subqueries (``bh-vje85`` E3).

**Dolt 2.7** (``bh-rvznw``, ``docs/spikes/bh-rvznw-write-guard-dolt-2.7.md``) runs statements
after a ``CALL``, keeps procedure DML in transactions and runs every row's trigger body, so the
same DDL leaves one mark per ROW there; refusal, refusal rollback and the guarded/unguarded split
are unchanged. The shape stays the 2.3.5-safe one on every version on purpose: these triggers are
committed data that every replica of a hive runs, whatever Dolt it has, and a shape only 2.7
honours (the mark inside the procedure, or after the ``CALL``) would lose marks on a 2.3.5
replica. The canary asserts each measured version's behaviour (``DOLT_PROFILES`` in
``tests/harness/trigger_canary.py``).

**Install order** (``bh-jbb6r``): fence tables (and, on a first install, their seed rows), then
the guard, then the monotonic triggers last. The install is idempotent: tables are
``CREATE … IF NOT EXISTS`` (the fence's DATA is never dropped), seed rows are written only when
``bh_writer`` is absent (decided by the caller from a read, not by a subquery), and every
procedure and trigger is drop-then-create.

Pure: strings and names only. Running them is :mod:`beadhive.fence_data`'s job.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

__all__ = [
    "ADOPT_SENTINEL_PREFIX",
    "CUTOVER_SENTINEL_PREFIX",
    "EVENTS",
    "FENCE_TABLES",
    "GUARDED_IF_PRESENT",
    "GUARDED_TABLES",
    "GUARD_PROCEDURE",
    "GUARD_REFUSAL",
    "IGNORE_PATTERN",
    "INSTALL_COMMIT_MESSAGE",
    "LOCAL_IDENT_TABLE",
    "MONOTONIC_REFUSAL",
    "MONOTONIC_TRIGGERS",
    "PRESENT_TABLES_QUERY",
    "ROLES",
    "TRIGGER_COUNT",
    "UNGUARDED_BD_TABLES",
    "fence_table_statements",
    "guard_statements",
    "guard_trigger_names",
    "guarded_tables",
    "ident_statements",
    "cutover_sentinel_statements",
    "drop_ident_statements",
    "install_statements",
    "monotonic_statements",
    "present_tables",
    "quote",
    "render_script",
    "rollback_statements",
    "seed_statements",
    "table_guard_names",
    "trigger_count",
    "trigger_names",
]

#: Every VERSIONED table bd 1.3 writes (schema v66), less ``child_counters`` and ``metadata``
#: (the ``bh-sieai`` set, condition 9). The ``dolt_ignore``'d ones — ``events``, ``leases``,
#: ``local_metadata``, ``repo_mtimes``, ``bd_events_*``, ``ignored_schema_migrations``,
#: ``wisps``/``wisp_*`` — never merge or push, so a guard there would fence nothing;
#: ``schema_migrations`` is bd's own cursor.
GUARDED_TABLES: tuple[str, ...] = (
    "issues",
    "dependencies",
    "labels",
    "comments",
    "config",
    "issue_counter",
    "issue_snapshots",
    "compaction_snapshots",
    "custom_statuses",
    "custom_types",
    "federation_peers",
    "routes",
    "interactions",
    "provenance_events",
)

#: Versioned tables bd 1.4 adds (schema v74, migrations 0067-0074), guarded exactly like
#: :data:`GUARDED_TABLES` (only the writer writes them, ``bh-h4a82k.6``) but only on a store that
#: HAS them: a v66 store (bd 1.3) gets no trigger, and its install, trigger set and count are
#: unchanged. With bd's versioned history on, ``issue_versions`` takes a row per create, update,
#: close and delete and ``store_epoch`` its singleton; ``id_tombstones`` takes the ids a retention
#: sweep retires and ``epoch_minted_addresses`` the addresses minted per epoch. The v74
#: ``wisp_id_tombstones`` is ``dolt_ignore``'d by bd's own ``wisp_%`` pattern.
GUARDED_IF_PRESENT: tuple[str, ...] = (
    "epoch_minted_addresses",
    "id_tombstones",
    "issue_versions",
    "store_epoch",
)

#: Versioned bd tables deliberately left unguarded (``bh-sieai`` E6):
#:
#: * ``child_counters`` — Dolt refuses ANY multi-table ``DELETE`` on a table with triggers, and
#:   bd's clone-local migration 0011 runs one on every fresh clone (a guard there stops
#:   ``bd init`` joining the hive). A counter bump only happens inside the transaction of the
#:   guarded child ``INSERT`` into ``issues``, which refuses the whole transaction.
#: * ``metadata`` — bd writes clone-local values there on every join and import, from
#:   non-writers too.
UNGUARDED_BD_TABLES: tuple[str, ...] = ("child_counters", "metadata")

EVENTS: tuple[str, ...] = ("insert", "update", "delete")
FENCE_TABLES: tuple[str, ...] = ("bh_writer", "bh_epoch_live", "bh_write_mark")
LOCAL_IDENT_TABLE = "bh_local_ident"
#: The ``dolt_ignore`` pattern that keeps every node-local ``bh_local_*`` table out of commits.
IGNORE_PATTERN = "bh_local_%"
GUARD_PROCEDURE = "bh_guard_check"
MONOTONIC_TRIGGERS: tuple[str, ...] = ("bh_writer_monotonic", "bh_epoch_live_monotonic")
#: ``replica`` (the default) is guarded; ``branch`` marks a branch-path frame whose local
#: ``main`` is a staging branch bh publishes to a frame-private ref (``bh-sieai`` R2).
ROLES: tuple[str, ...] = ("replica", "branch")
#: Every bump inserts a ``bh_write_mark`` row with this id prefix (condition 1).
ADOPT_SENTINEL_PREFIX = "adopt-"
INSTALL_COMMIT_MESSAGE = "bh: install in-data epoch fence and write guard"
#: The per-hive cutover (``bh-32379`` C3) inserts a ``cutover-<epoch>`` mark beside the seed's
#: ``adopt-<epoch>`` one, so the cutover commit is recognisable in ``bh_write_mark`` until the
#: next adopt retires it.
CUTOVER_SENTINEL_PREFIX = "cutover-"

GUARD_REFUSAL = "bh-guard: this replica is not the bh_writer for main"
MONOTONIC_REFUSAL = "bh: fence epoch must increase"

_DELIMITER = "//"


def quote(value: object) -> str:
    """A SQL string literal (backslash and quote escaped)."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def _ident(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"not a plain SQL identifier: {name!r}")
    return name


def guard_trigger_names(tables: Iterable[str] = GUARDED_TABLES) -> list[str]:
    """``bh_guard_<table>_<ins|upd|del>`` for every guarded table and event."""
    return [f"bh_guard_{_ident(t)}_{ev[:3]}" for t in tables for ev in EVENTS]


def guarded_tables(present: Iterable[str] = ()) -> tuple[str, ...]:
    """The tables a store with tables ``present`` guards: every :data:`GUARDED_TABLES` table,
    then each :data:`GUARDED_IF_PRESENT` table that is in ``present`` (other names are ignored,
    so the store's whole table list may be passed)."""
    have = set(present)
    return (*GUARDED_TABLES, *(t for t in GUARDED_IF_PRESENT if t in have))


def trigger_names(present: Iterable[str] = ()) -> list[str]:
    """Every ``bh_*`` trigger a complete install carries on a store with tables ``present``
    (the default, none of :data:`GUARDED_IF_PRESENT`, is a schema v66 store)."""
    return [*guard_trigger_names(guarded_tables(present)), *MONOTONIC_TRIGGERS]


def trigger_count(present: Iterable[str] = ()) -> int:
    """How many ``bh_*`` triggers a complete install carries on a store with tables ``present``.
    A node short of them refuses to act as writer (condition 9)."""
    return len(trigger_names(present))


def table_guard_names() -> dict[str, tuple[str, ...]]:
    """Each :data:`GUARDED_IF_PRESENT` table's guard triggers: expected only where it exists."""
    return {t: tuple(guard_trigger_names((t,))) for t in GUARDED_IF_PRESENT}


#: The count on a schema v66 store (bd 1.3): 42 guard triggers + 2 monotonic fence triggers.
#: Derived, like every other count: a v74 store's is ``trigger_count(present_tables(rows))``.
TRIGGER_COUNT = trigger_count()

#: Which :data:`GUARDED_IF_PRESENT` tables this database has (one ``table_name`` per row).
PRESENT_TABLES_QUERY = (
    "SELECT table_name FROM information_schema.tables WHERE table_schema = database() "
    "AND table_name IN (" + ", ".join(f"'{_ident(t)}'" for t in GUARDED_IF_PRESENT) + ")"
)


def present_tables(rows: Iterable[Mapping[str, object]]) -> frozenset[str]:
    """The table names in :data:`PRESENT_TABLES_QUERY`'s rows (whatever the column's case)."""
    return frozenset(str(next(iter(row.values()))) for row in rows if row)


# ---- statements ------------------------------------------------------------------------------


def fence_table_statements() -> list[str]:
    """The three fence tables and the ``dolt_ignore`` row, all idempotent."""
    return [
        "CREATE TABLE IF NOT EXISTS bh_writer (id INT PRIMARY KEY, frame VARCHAR(64) NOT NULL, "
        "epoch BIGINT NOT NULL, revision VARCHAR(64) NOT NULL)",
        "CREATE TABLE IF NOT EXISTS bh_epoch_live (id INT PRIMARY KEY, epoch BIGINT NOT NULL, "
        "UNIQUE KEY bh_epoch_live_epoch (epoch))",
        "CREATE TABLE IF NOT EXISTS bh_write_mark (id VARCHAR(64) PRIMARY KEY, "
        "epoch BIGINT NOT NULL, tbl VARCHAR(64) NOT NULL DEFAULT '', "
        "CONSTRAINT bh_write_mark_epoch FOREIGN KEY (epoch) REFERENCES bh_epoch_live (epoch))",
        f"REPLACE INTO dolt_ignore VALUES ({quote(IGNORE_PATTERN)}, 1)",
    ]


def seed_statements(writer: str, epoch: int, revision: str) -> list[str]:
    """First-install seed: name ``writer`` at ``epoch`` and insert the ``adopt-<epoch>``
    sentinel. Only for a node whose ``bh_writer`` does not exist yet (the caller reads that)."""
    epoch = int(epoch)
    if epoch < 1:
        raise ValueError(f"fence epoch must be >= 1 (got {epoch})")
    return [
        f"INSERT INTO bh_writer VALUES (1, {quote(writer)}, {epoch}, {quote(revision)})",
        f"INSERT INTO bh_epoch_live VALUES (1, {epoch})",
        f"INSERT INTO bh_write_mark (id, epoch, tbl) VALUES "
        f"({quote(ADOPT_SENTINEL_PREFIX + str(epoch))}, {epoch}, 'bh_writer')",
    ]


_PROCEDURE = f"""CREATE PROCEDURE {GUARD_PROCEDURE}()
begin
  declare w varchar(64);
  declare me varchar(64);
  declare r varchar(16);
  select frame into w from bh_writer where id = 1;
  select frame, role into me, r from {LOCAL_IDENT_TABLE} where id = 1;
  if coalesce(r, '') <> 'branch' and (w is null or me is null or w <> me) then
    signal sqlstate '45000' set message_text = '{GUARD_REFUSAL}';
  end if;
end"""

_GUARD_TRIGGER = """CREATE TRIGGER {name} BEFORE {event} ON `{table}` FOR EACH ROW
begin
  declare e bigint;
  if coalesce(active_branch(), 'main') = 'main' then
    select epoch into e from bh_writer where id = 1;
    insert into bh_write_mark (id, epoch, tbl) values (uuid(), e, '{table}');
    call bh_guard_check();
  end if;
end"""

_MONOTONIC_TRIGGER = f"""CREATE TRIGGER {{name}} BEFORE UPDATE ON {{table}} FOR EACH ROW
begin
  if new.epoch <= old.epoch then
    signal sqlstate '45000' set message_text = '{MONOTONIC_REFUSAL}';
  end if;
end"""


def guard_statements(tables: Sequence[str] = GUARDED_TABLES) -> list[str]:
    """The ``bh-sieai`` guard, drop-then-create: the procedure, then 3 triggers per table.

    In every trigger the mark is inserted inline BEFORE the ``CALL`` and the ``CALL`` is the last
    statement (Dolt 2.3.5 skips statements after it, and drops procedure DML inside bd's explicit
    transactions; 2.7 does neither but runs the same shape, leaving one mark per row). The fence
    is read into a DECLAREd local, never an ``@`` variable."""
    out = [f"DROP PROCEDURE IF EXISTS {GUARD_PROCEDURE}", _PROCEDURE]
    for table in tables:
        for event in EVENTS:
            name = f"bh_guard_{_ident(table)}_{event[:3]}"
            out.append(f"DROP TRIGGER IF EXISTS {name}")
            out.append(_GUARD_TRIGGER.format(name=name, event=event.upper(), table=table))
    return out


def monotonic_statements() -> list[str]:
    """The two monotonic ``BEFORE UPDATE`` fence triggers, drop-then-create (installed LAST)."""
    out: list[str] = []
    for name, table in zip(MONOTONIC_TRIGGERS, ("bh_writer", "bh_epoch_live"), strict=True):
        out.append(f"DROP TRIGGER IF EXISTS {name}")
        out.append(_MONOTONIC_TRIGGER.format(name=name, table=table))
    return out


def install_statements(
    seed: tuple[str, int, str] | None = None, present: Iterable[str] = ()
) -> list[str]:
    """The whole install in the composed order (``bh-jbb6r``): fence tables, the seed rows when
    ``seed = (writer, epoch, revision)`` is given (first install only), the guard on
    :func:`guarded_tables` of the store's tables ``present``, then the monotonic triggers last.

    ``present`` must come from a read of the store (:data:`PRESENT_TABLES_QUERY`): a trigger on
    a table the store lacks fails the install, and one left out leaves that table unfenced."""
    out = fence_table_statements()
    if seed is not None:
        out += seed_statements(*seed)
    return out + guard_statements(guarded_tables(present)) + monotonic_statements()


def ident_statements(frame: str, role: str = "replica") -> list[str]:
    """This node's ``bh_local_ident`` row. Never staged: run only once the ``dolt_ignore`` row
    is committed (:func:`beadhive.fence_data.FenceNode.provision_ident` enforces it)."""
    if role not in ROLES:
        raise ValueError(f"unknown guard role {role!r} (expected one of {ROLES})")
    if not frame:
        raise ValueError("a node identity needs a frame name")
    return [
        f"CREATE TABLE IF NOT EXISTS {LOCAL_IDENT_TABLE} (id INT PRIMARY KEY, "
        "frame VARCHAR(64), role VARCHAR(16) DEFAULT 'replica')",
        f"REPLACE INTO {LOCAL_IDENT_TABLE} VALUES (1, {quote(frame)}, {quote(role)})",
    ]


def cutover_sentinel_statements(epoch: int) -> list[str]:
    """The ``cutover-<epoch>`` sentinel mark (``bh-32379`` C3), committed with the seed."""
    epoch = int(epoch)
    return [
        f"INSERT INTO bh_write_mark (id, epoch, tbl) VALUES "
        f"({quote(CUTOVER_SENTINEL_PREFIX + str(epoch))}, {epoch}, 'bh_writer')"
    ]


def rollback_statements() -> list[str]:
    """Rollback R3 (``bh-32379`` §3): drop every ``bh_*`` trigger any schema carries (those on
    :data:`GUARDED_IF_PRESENT` too: ``DROP TRIGGER IF EXISTS`` needs no table) and the guard
    procedure, then the fence tables, FK child before its parent.

    The ``dolt_ignore`` row ``bh_local_%`` is deliberately KEPT: dropping it would let a later
    ``commit -A`` on a replica stage that replica's leftover identity table."""
    out = [f"DROP TRIGGER IF EXISTS {name}" for name in trigger_names(GUARDED_IF_PRESENT)]
    out.append(f"DROP PROCEDURE IF EXISTS {GUARD_PROCEDURE}")
    out += [f"DROP TABLE IF EXISTS {table}" for table in reversed(FENCE_TABLES)]
    return out


def drop_ident_statements() -> list[str]:
    """Rollback R5: this node forgets its ``bh_local_ident`` (node-local, never committed)."""
    return [f"DROP TABLE IF EXISTS {LOCAL_IDENT_TABLE}"]


def render_script(statements: Sequence[str]) -> str:
    """One ``delimiter //`` script for ``dolt sql`` (the Dolt CLI splits on ``;`` even inside
    ``BEGIN … END``). Each statement ends ``//``, so a trigger reads ``…\\nend//``."""
    body = "".join(f"{s}{_DELIMITER}\n" for s in statements)
    return f"delimiter {_DELIMITER}\n{body}delimiter ;\n"
