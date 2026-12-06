"""Dolt/bd trigger-semantics canary (bh-p07dv; ADR condition 9). A contract, not a spike.

The hive write guard and in-data epoch fence are shaped by Dolt/bd trigger behaviour measured on
the pinned binaries (``bh-sieai`` Evidence 1 + Recommendation 5, ``bh-vje85``, ``bh-jbb6r`` E6).
This suite re-asserts every one of those behaviours, so a Dolt or bd pin bump that changes them
fails here -- with a message naming the condition-9 assumption -- before it ships. Wiring and
selection: :mod:`harness.trigger_canary` and the comment beside the pins in ``flake.nix``.
Run just this suite with ``just fence-canary``.

Also part of the canary (``fence_canary`` marker, not duplicated here): the bh-sieai
merge/cherry-pick/revert trigger contract and bh-wtsrc E3's invoker-checked trigger DML (both in
``packages/beadhive-hq-storage-dolt/tests/test_dolt_semantics_int.py``), and every statement
shape against the product guard on the CLI and a sql-server session, the full guarded/unguarded
split and the wrong-profile cross-check (``tests/test_fence_guard_shapes_int.py``, bh-i9pfdm).

Every Dolt process runs with its own ``HOME`` / ``DOLT_ROOT_PATH`` under ``tmp_path``; the one
``sql-server`` this starts is private to the test, on its own port and data dir.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
import warnings

import pytest

from harness import composed_fence as cf
from harness import epoch_fence as ef
from harness import trigger_canary as tc
from harness import write_guard as wg
from harness.world import free_port
from harness.writer_fencing import BD_EMBEDDED, DOLT_CLI

pytestmark = [
    pytest.mark.integration,
    pytest.mark.fence_canary,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None, reason="bd/dolt not installed"
    ),
]

expect = tc.expect


def test_installed_dolt_and_bd_satisfy_the_configured_ranges(capsys):
    """The canary measures the binaries on PATH; they must satisfy the configured ranges, or a
    green run says nothing about the pin. The exact versions proved are always printed (and
    recorded as a pytest property) so a green canary still names the binaries it ran against."""
    ranges = tc.canary_ranges()
    installed = tc.installed_versions()
    violations = tc.range_violations(installed, ranges)
    mismatch = tc.pin_mismatch(installed)
    with capsys.disabled():
        print(f"\nfence canary proved: {tc.proof_line(installed, ranges)}")
        if mismatch:
            print(f"fence canary: WARNING: {mismatch}")
    if mismatch:
        # bh-e11pm: say so loudly, but do not fail. A host whose toolchain predates the pin runs
        # the best-effort Dolt (2.3.5) until the operator moves it; the range above still bounds
        # what may run at all.
        warnings.warn(mismatch, tc.ToolchainPinMismatch, stacklevel=1)
    expect(
        not violations,
        "the canary runs on Dolt/bd binaries inside the configured ranges",
        "; ".join(violations),
    )


def test_installed_dolt_has_a_measured_trigger_profile(capsys):
    """Per-version expectations (bh-rvznw): every engine assertion below reads the installed
    Dolt's measured profile. A Dolt in no measured band is refused here, even inside the range."""
    profile = tc.installed_dolt_profile()
    with capsys.disabled():
        print(f"\nfence canary profile: {profile.name}")
    assert profile.spec.contains(tc.installed_versions()["dolt"], prereleases=True)


# --------------------------------------------------------------------------------------------
# The guard's own shape, statically and on the engine


def test_guard_ddl_inserts_the_mark_inline_before_a_final_call():
    expect(
        tc.guard_shape_violations(wg.guard_ddl()) == [],
        "BEFORE-trigger inline mark insert with the CALL last",
        "; ".join(tc.guard_shape_violations(wg.guard_ddl())),
    )
    expect(
        tc.composed_trigger_total() == tc.COMPOSED_TRIGGER_COUNT,
        f"the composed fence + guard script installs {tc.COMPOSED_TRIGGER_COUNT} triggers",
        f"script creates {tc.composed_trigger_total()}",
    )


def test_guard_marks_every_writer_statement_once_and_refusal_rolls_it_back(tmp_path):
    tc.check_guard_marks(tc.DoltRepo(tmp_path), wg.guard_ddl(("issues",)))


def _mark_in_procedure(ddl: str) -> str:
    """A plausible regression: the mark insert moved from the trigger into the procedure."""
    inline = "    insert into bh_write_mark (id, epoch, tbl) values (uuid(), e, 'issues');\n"
    assert inline in ddl
    return ddl.replace(inline, "").replace(
        "  select frame into w from bh_writer where id = 1;\n",
        "  select frame into w from bh_writer where id = 1;\n"
        "  insert into bh_write_mark (id, epoch, tbl) select uuid(), epoch, 'issues' "
        "from bh_writer where id = 1;\n",
    )


def _mark_after_call(ddl: str) -> str:
    """The other plausible regression: the CALL is no longer the last statement."""
    inline = "    insert into bh_write_mark (id, epoch, tbl) values (uuid(), e, 'issues');\n"
    call = "    call bh_guard_check();\n"
    return ddl.replace(inline + call, call + inline)


def _mark_dropped(ddl: str) -> str:
    """A guard that checks but never stamps: unsafe on every engine (no mark, no FK fence)."""
    inline = "    insert into bh_write_mark (id, epoch, tbl) values (uuid(), e, 'issues');\n"
    assert inline in ddl
    return ddl.replace(inline, "")


def _engine_drops_the_mark(flip, profile: tc.DoltProfile) -> bool:
    """Whether ``profile``'s engine loses marks under ``flip`` (so the engine check must fail)."""
    if flip is _mark_in_procedure:
        return profile.proc_dml_dropped_in_txn
    if flip is _mark_after_call:
        return profile.after_call_skipped
    return True


@pytest.mark.parametrize("flip", [_mark_in_procedure, _mark_after_call, _mark_dropped])
def test_a_flipped_guard_fails_the_canary_naming_condition_9(tmp_path, flip):
    """Non-vacuity, per version. The static shape check refuses every flip on every band: the
    committed guard DDL is shared by replicas that may run different Dolt versions, so a shape
    only a newer engine honours is still unsafe. The engine check fails wherever the installed
    engine really loses the mark under the flip. On 2.7 the mark-in-procedure and mark-after-CALL
    shapes keep their marks (R5.2/R5.3 fixed), and that is pinned too, so the day it changes the
    canary goes red; ``_mark_dropped`` fails the engine check on every band."""
    flipped = flip(wg.guard_ddl(("issues",)))
    assert tc.guard_shape_violations(flipped)
    profile = tc.installed_dolt_profile()
    if _engine_drops_the_mark(flip, profile):
        with pytest.raises(tc.AssumptionBroken, match=r"condition 9 .*inline mark insert"):
            tc.check_guard_marks(tc.DoltRepo(tmp_path), flipped, profile=profile)
    else:
        tc.check_guard_marks(tc.DoltRepo(tmp_path), flipped, profile=profile)


# --------------------------------------------------------------------------------------------
# bh-sieai R5: the Dolt trigger bugs the guard's shape works around, pinned as expected


_R5_SCHEMA = """
create table m (id varchar(36) primary key, src varchar(32));
create table w (id int primary key, frame varchar(16), e int);
insert into w values (1, 'A', 7);
create table probe_uv (id int primary key);
create table probe_after (id int primary key);
create table probe_txn (id int primary key);
create table probe_rows (id int primary key);
create table probe_is (id int primary key);
create table probe_sq (id int primary key);
create table probe_mt (id int primary key);
create table ident_present (id int primary key);
insert into probe_mt values (1), (2);
delimiter //
create procedure nop() begin declare x int; set x = 1; end//
create procedure mark(in s varchar(32)) begin insert into m values (uuid(), s); end//
create trigger uv before insert on probe_uv for each row begin
  set @w = (select frame from w where id = 1);
  set @me = 'B';
  if @w <> @me then signal sqlstate '45000' set message_text = 'uv refused'; end if;
end//
create trigger aft before insert on probe_after for each row begin
  call nop(); insert into m values (uuid(), 'after-call');
end//
create trigger txn before insert on probe_txn for each row begin call mark('in-proc'); end//
create trigger rws before insert on probe_rows for each row begin
  insert into m values (uuid(), concat('row-', new.id)); call nop();
end//
create procedure is_check() begin
  declare n int;
  select count(*) into n from information_schema.tables
    where table_schema = database() and table_name = 'ident_present';
  if n = 0 then signal sqlstate '45000' set message_text = 'information_schema saw 0'; end if;
end//
create trigger isc before insert on probe_is for each row begin call is_check(); end//
create trigger sqt before insert on probe_sq for each row begin
  insert into m values (uuid(), (select frame from w where id = 1));
end//
create trigger mtd before delete on probe_mt for each row begin
  insert into m values (uuid(), 'mt');
end//
delimiter ;
call dolt_commit('-Am', 'r5 probes');
"""


def test_r5_dolt_trigger_bugs_still_behave_as_the_guard_assumes(tmp_path):
    """bh-sieai Recommendation 5 on the Dolt CLI engine (the same engine the frame's
    sql-server runs), per measured band (:data:`harness.trigger_canary.DOLT_PROFILES`). R5.1,
    R5.5, R5.6 and R5.8 are bugs on every band; R5.2 to R5.4 are bugs on 2.3 and fixed on 2.7.
    Each is pinned to its band's measured state: a fix or a regression turns the canary red, so
    the guard's workaround is re-evaluated rather than silently kept or silently relied on."""
    profile = tc.installed_dolt_profile()
    repo = tc.DoltRepo(tmp_path)
    repo.ok("sql", stdin=_R5_SCHEMA)

    def marks(src: str) -> int:
        return repo.count(f"select count(*) from m where src like '{src}'")

    # 1. @user-variable comparison in a trigger IF fails OPEN.
    expect(
        repo.run("sql", "-q", "insert into probe_uv values (1)").returncode == 0,
        "R5.1 an @user-variable IF comparison in a trigger fails open (guard uses DECLAREd locals)",
    )
    # 2. Statements after a CALL in a trigger body: skipped on 2.3, run on 2.7.
    repo.ok("sql", "-q", "insert into probe_after values (1)")
    skipped = profile.after_call_skipped
    expect(
        marks("after-call") == (0 if skipped else 1),
        f"R5.2 statements after a CALL in a trigger are {'skipped' if skipped else 'run'} "
        f"on {profile.name}",
        f"{marks('after-call')} after-call marks",
    )
    # 3. Procedure DML from a trigger: kept under autocommit; inside BEGIN ... COMMIT dropped on
    #    2.3, kept on 2.7.
    repo.ok("sql", "-q", "insert into probe_txn values (1)")
    repo.ok("sql", stdin="begin;\ninsert into probe_txn values (2);\ncommit;\n")
    dropped = profile.proc_dml_dropped_in_txn
    expect(
        marks("in-proc") == (1 if dropped else 2),
        "R5.3 DML in a trigger-CALLed procedure is "
        f"{'dropped' if dropped else 'kept'} inside an explicit transaction on {profile.name}",
        f"{marks('in-proc')} of 2 procedure marks kept",
    )
    # 4. After a CALL, later rows of the statement: skip the trigger body on 2.3 (one mark per
    #    statement), run it on 2.7 (one mark per row).
    repo.ok("sql", "-q", "insert into probe_rows values (1), (2), (3)")
    first_only = profile.first_row_only
    expect(
        marks("row-%") == tc.expected_marks(profile, 3),
        "R5.4 "
        + (
            "only the first row's trigger body runs after a CALL (one mark per statement)"
            if first_only
            else "every row's trigger body runs after a CALL (one mark per row)"
        )
        + f" on {profile.name}",
        f"{marks('row-%')} row marks for 3 rows",
    )
    # 5. information_schema inside a CALLed procedure reads 0 rows from the second row on.
    repo.ok("sql", "-q", "insert into probe_is values (1)")
    later = tc.refusal(repo.run("sql", "-q", "insert into probe_is values (2), (3)"))
    expect(
        later is not None and "information_schema saw 0" in later,
        "R5.5 information_schema reads 0 rows for later rows inside a CALLed procedure",
        later or "accepted",
    )
    # 6. A multi-table DELETE is refused on any table with triggers (why child_counters is
    #    unguarded: bd's migration 0011 runs one on every fresh clone).
    multi = tc.refusal(repo.run("sql", "-q", "delete t from probe_mt t join w on t.id = w.id"))
    expect(
        multi is not None and "does not support triggers" in multi,
        "R5.6 multi-table DELETE is refused on a table with triggers",
        multi or "accepted",
    )
    # 8 (already known upstream). A scalar subquery inside INSERT ... VALUES in a trigger.
    scalar = tc.refusal(repo.run("sql", "-q", "insert into probe_sq values (1)"))
    expect(
        scalar is not None and "unable to find field with index" in scalar,
        "R5.8 a scalar subquery inside INSERT ... VALUES in a trigger hits the Dolt field bug",
        scalar or "accepted",
    )
    # Not a bug, but the guard's fail-closed default: active_branch() is NULL when detached.
    # Compared as a string the guard's own COALESCE yields, not as a rendered boolean: Dolt's CSV
    # output prints a boolean `true` up to 2.3.x and `1` from 2.4.2 on (bh-2uwj1).
    repo.ok("tag", "t1", "main")
    detached = repo.ok(
        "sql",
        "-r",
        "csv",
        "-q",
        "use `canary/t1`; select coalesce(active_branch(), 'main') b, "
        "if(active_branch() is null, 'null', 'set') d",
    )
    expect(
        detached.split() == ["b,d", "main,null"],
        "active_branch() is NULL on a detached revision (COALESCE(..., 'main') fails closed)",
        detached,
    )


def test_dolt_diff_table_drops_commits_on_merged_histories(tmp_path):
    """bh-uz46l (M1) on Dolt 2.3.5: ``dolt_diff_<table>`` silently omits commits once the history
    contains a merge -- an adopt commit beside a merge vanished from ``dolt_diff_bh_writer``.
    ``fence_audit`` therefore reads ``dolt_history_<table>`` joined with
    ``dolt_log('--parents', head)``. Pinned AS A BUG: if a bump fixes (or changes) it, the canary
    goes red so the audit's workaround is re-evaluated rather than silently kept."""
    repo = tc.DoltRepo(tmp_path)
    repo.ok(
        "sql",
        "-q",
        "create table t (id int primary key, v int); call dolt_commit('-Am', 'base')",
    )
    repo.ok("checkout", "-b", "side")
    repo.ok("sql", "-q", "insert into t values (1, 1); call dolt_commit('-Am', 'side')")
    repo.ok("checkout", "main")
    repo.ok("sql", "-q", "insert into t values (2, 2); call dolt_commit('-Am', 'main-a')")
    repo.ok("merge", "side", "--no-ff", "-m", "merge side")
    repo.ok("sql", "-q", "insert into t values (3, 3); call dolt_commit('-Am', 'beside')")

    changed = {
        row["message"]
        for row in repo.rows(
            "select distinct l.message from dolt_history_t h "
            "join dolt_log l on l.commit_hash = h.commit_hash"
        )
    }
    expect(
        {"main-a", "side", "beside"} <= changed,
        "dolt_history_<table> keeps every commit that touched the table (the audit's source)",
        f"saw {sorted(changed)}",
    )
    diffed = {
        row["message"]
        for row in repo.rows(
            "select distinct l.message from dolt_diff_t d "
            "join dolt_log l on l.commit_hash = d.to_commit"
        )
    }
    expect(
        "main-a" not in diffed,
        "dolt_diff_<table> silently drops a commit on a merged history (fence_audit avoids it)",
        f"dolt_diff_t now lists {sorted(diffed)}; if Dolt fixed it, re-evaluate fence_audit",
    )
    parents = repo.count("select count(*) from dolt_log('--parents', 'main')")
    expect(
        parents == 6,
        "dolt_log('--parents', head) lists the full reachable history (the audit's ancestry)",
        f"{parents} commits",
    )


def test_datetime6_minus_interval_drops_fractional_seconds(tmp_path):
    """bh-7crof on Dolt 2.3.5: ``DATETIME(6) - INTERVAL n SECOND`` loses the fractional seconds
    (the result is rounded to a whole second), so an ``x > UTC_TIMESTAMP(6) - INTERVAL ttl
    SECOND`` freshness cutoff is off by up to half a second. M9's ``ELIGIBILITY_SQL`` therefore
    uses ``TIMESTAMPDIFF(MICROSECOND, ...) < ttl * 1000000``, which this pins as exact. Pinned
    per band (docs/upstream dolt-5): a bug on 2.3, fixed on 2.7.7. ``TIMESTAMPDIFF`` is exact on
    both, so the workaround stays correct everywhere; a change on either band turns the canary
    red."""
    profile = tc.installed_dolt_profile()
    repo = tc.DoltRepo(tmp_path)
    (row,) = repo.rows(
        "select cast('2026-01-01 00:00:00.700000' as datetime(6)) - interval 1 second as up, "
        "cast('2026-01-01 00:00:00.300000' as datetime(6)) - interval 1 second as down, "
        "timestampdiff(microsecond, cast('2026-01-01 00:00:00' as datetime(6)), "
        "cast('2026-01-01 00:00:01.700000' as datetime(6))) as us"
    )
    expect(
        int(row["us"]) == 1_700_000,
        "TIMESTAMPDIFF(MICROSECOND, ...) keeps fractional seconds (M9 freshness relies on it)",
        f"saw {row['us']}",
    )
    if profile.datetime_interval_rounds_bug:
        expect(
            (row["up"], row["down"]) == ("2026-01-01 00:00:00", "2025-12-31 23:59:59"),
            f"DATETIME(6) - INTERVAL n SECOND rounds away the fraction on {profile.name} "
            "(M9 avoids it)",
            f"saw {row}; if Dolt fixed it, the TIMESTAMPDIFF workaround may be revisited",
        )
    else:
        expect(
            (row["up"], row["down"])
            == ("2025-12-31 23:59:59.700000", "2025-12-31 23:59:59.300000"),
            f"DATETIME(6) - INTERVAL n SECOND keeps the fraction on {profile.name}",
            f"saw {row}",
        )


@pytest.mark.dolt_server
def test_r5_commit_ancestors_where_on_a_merge_head_fails_max1row_on_sql_server(tmp_path):
    """R5.7 is sql-server-only: a ``WHERE commit_hash = hashof('HEAD')`` on
    ``dolt_commit_ancestors`` fails ``max1Row`` once HEAD is a merge commit (the Dolt CLI answers
    it). The fence's audit filters ancestry client-side because of it, which stays correct
    either way. Pinned per band: the bug on 2.3, fixed on 2.7.7 (the server answers both merge
    parents, as the CLI does)."""
    profile = tc.installed_dolt_profile()
    repo = tc.DoltRepo(tmp_path)
    repo.ok("sql", "-q", "create table t (id int primary key); call dolt_commit('-Am', 'base')")
    repo.ok(
        "sql",
        "-q",
        "call dolt_checkout('-b', 'side'); insert into t values (1); "
        "call dolt_commit('-Am', 'side')",
    )
    repo.ok("sql", "-q", "insert into t values (2); call dolt_commit('-Am', 'main')")
    repo.ok("merge", "side", "-m", "merge side")
    # The merge head's parents, read without the WHERE shape (unfiltered, filtered here).
    head = repo.rows("select hashof('HEAD') h")[0]["h"]
    parents = {
        r["parent_hash"]
        for r in repo.rows("select commit_hash, parent_hash from dolt_commit_ancestors")
        if r["commit_hash"] == head
    }
    assert len(parents) == 2, parents
    port = free_port()
    log = (tmp_path / "server.log").open("w")
    server = subprocess.Popen(
        ["dolt", "sql-server", "-H", "127.0.0.1", "-P", str(port)],
        cwd=repo.dir,
        env=repo.env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, "server down"
                time.sleep(0.1)
        client = ["--host", "127.0.0.1", "--port", str(port), "--no-tls", "-u", "root"]
        client += ["--password", "", "--use-db", "canary", "sql"]
        query = "select parent_hash from dolt_commit_ancestors where commit_hash = hashof('HEAD')"
        answer = repo.run(*client, "-r", "csv", "-q", query)
        if profile.ancestors_max1row_bug:
            on_server = tc.refusal(answer)
            expect(
                on_server is not None and "max1Row" in on_server,
                "R5.7 dolt_commit_ancestors WHERE on a merge head fails max1Row on the "
                f"sql-server on {profile.name}",
                on_server or "answered",
            )
        else:
            expect(
                answer.returncode == 0 and set(answer.stdout.split()[1:]) == parents,
                "R5.7 dolt_commit_ancestors WHERE on a merge head answers both parents on the "
                f"sql-server on {profile.name}",
                f"server: {(answer.stdout + answer.stderr).strip()!r}; parents: {sorted(parents)}",
            )
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=30)
        log.close()


# --------------------------------------------------------------------------------------------
# The composed install through bd's own engine (bh-jbb6r E6, bh-vje85 conditions 1-4)


def test_composed_install_on_bd_holds_every_fence_trigger_assumption(tmp_path):
    """A real bd 1.3 embedded writer (bd's linked Dolt) and a Dolt CLI replica on one remote,
    git-mode HQ (no server). Pins: the 44-trigger count, ``bh_local_%`` staying unstaged,
    bd's own write stamping an inline mark, monotonic BEFORE UPDATE refusal and FK epoch
    retirement."""
    with cf.composed_world(tmp_path, [("a", BD_EMBEDDED), ("c", DOLT_CLI)], hq_mode="git") as w:
        a, c = w["a"], w["c"]
        writer, epoch = cf.local_writer(a)
        assert writer == "a"

        for frame in (a, c):
            count = cf.trigger_count(frame)
            expect(
                count == tc.COMPOSED_TRIGGER_COUNT,
                f"a composed install leaves {tc.COMPOSED_TRIGGER_COUNT} bh_ triggers "
                "(adopt refuses to act as writer when short)",
                f"{frame.name} ({frame.kind}) has {count}",
            )
            staged = frame.query(
                "select table_name from dolt_status where table_name like 'bh_local_%'"
            )
            expect(
                "bh_local_ident" in frame.tables() and staged == [],
                "dolt_ignore'd bh_local_% stays unstaged (identity never committed or pushed)",
                f"{frame.name}: dolt_status lists {staged}",
            )

        # bd's write runs inside withRetryTx: the inline mark must survive it.
        def bd_marks() -> int:
            return a.query(
                f"select count(*) n from bh_write_mark where tbl = 'issues' and epoch = {epoch}"
            )[0]["n"]

        before = int(bd_marks())
        cf.write(a, "canary-bd-write").check()
        expect(
            int(bd_marks()) > before,
            "BEFORE-trigger inline mark insert survives bd's explicit-transaction write",
            f"{before} -> {bd_marks()} issues marks at epoch {epoch}",
        )

        # Monotonic BEFORE UPDATE on both fence tables (on the CLI replica; nothing is pushed).
        for stmt in (
            "update bh_writer set epoch = epoch where id = 1",
            "update bh_epoch_live set epoch = epoch - 1 where id = 1",
        ):
            run = c.sql(stmt)
            expect(
                not run.ok and ef.MONOTONIC_REFUSAL in run.output,
                "monotonic BEFORE UPDATE trigger refuses a non-increasing fence epoch",
                f"{stmt!r}: {run.output.strip() or 'accepted'}",
            )

        # FK epoch retirement: the live epoch cannot move while marks point at it; the adopt
        # bump (retire, then move) can; and a mark at a retired epoch is a FK violation.
        moved = c.sql(f"update bh_epoch_live set epoch = {epoch + 1} where id = 1")
        expect(
            not moved.ok and "foreign key" in moved.output.lower(),
            "the bh_write_mark -> bh_epoch_live FK pins the live epoch while marks reference it",
            moved.output.strip() or "accepted",
        )
        ef.run_script(c, cf.bump_statements("c", epoch + 1)).check()
        retired = c.query(f"select count(*) n from bh_write_mark where epoch < {epoch + 1}")
        expect(retired[0]["n"] == 0, "the adopt bump retires every older epoch's marks")
        stale = c.sql(f"insert into bh_write_mark values ('stale', {epoch}, 'issues')")
        expect(
            not stale.ok and "foreign key" in stale.output.lower(),
            "a mark at a retired epoch is a foreign-key violation (FK epoch retirement)",
            stale.output.strip() or "accepted",
        )
