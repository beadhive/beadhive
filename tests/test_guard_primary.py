"""``guard_primary()`` — the multi-host write gate on the write verbs (bh-ytbb.9).

Covers the acceptance bar directly:
  * ``guard_primary(hive)`` lives in ``guard.py`` beside ``guard_hq_registry_write`` /
    ``guard_hub`` and follows the same shape (decide, echo, ``typer.Exit(1)``).
  * it is called from ``bh work assign|claim|submit|merge`` **and** ``bh plan file``;
  * reads — ready / list / show / brief / sync — are NEVER gated;
  * the refusal names the current holder and its expiry.

Plus the bead's spec-review requirement: the lease refusal must be **distinguishable** from
bd's pre-existing post-merge close failure (bh-r8el, ``cannot close: assignee is dev/X, actor
is <human>``), and ``guard_primary`` must not fire on the ``bd close --force`` retry an
operator runs afterwards.

The lease store is a scratch HQ clone under ``tmp_path`` with ``BH_HQ`` pointed at it — the
operator's real HQ is never read or written.
"""

from __future__ import annotations

import subprocess

import pytest
import typer

from beadhive import (
    cli,
    config,
    gitref,
    guard,
    host,
    host_lease,
    plan,
    registry,
    work,
    work_logic,
    work_merge,
)

PREFIX = "tt"
THIS_HOST = "11111111-1111-4111-8111-111111111111"
OTHER_HOST = "22222222-2222-4222-8222-222222222222"
THIRD_HOST = "33333333-3333-4333-8333-333333333333"
T0 = 1_800_000_000.0

# bd's own post-merge close failure (bh-r8el), verbatim in shape — the string this guard's
# refusal must never be confused with, and must never cause.
BD_CLOSE_FAILURE = "cannot close: assignee is dev/lease, actor is brian"


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)


@pytest.fixture
def hq(tmp_path, monkeypatch):
    """A scratch HQ clone this host's cached lease lives in (BH_HQ points here)."""
    path = tmp_path / "hq"
    path.mkdir()
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.invalid"], path)
    _git(["config", "user.name", "t"], path)
    monkeypatch.setenv("BH_HQ", str(path))
    return path


@pytest.fixture
def this_host(monkeypatch):
    monkeypatch.setattr(host, "host_id", lambda: THIS_HOST)
    return THIS_HOST


@pytest.fixture
def hive(tmp_path, monkeypatch):
    """A registered hive whose prefix the guard resolves to."""
    entry = {"provider": "github", "org": "o", "repo": "r", "prefix": PREFIX}
    monkeypatch.setattr(registry, "hive_dir_for", lambda _cfg, _hive: tmp_path / "hive")
    monkeypatch.setattr(registry, "entry_for_dir", lambda _cfg, _dir: entry)
    return entry


def _record_lease(hq_dir, lease):
    """Install a cached host lease at the LOCAL refs/bh/lease/<prefix> in the HQ clone —
    exactly what a won adopt CAS mirrors down (`host_lease.cache`)."""
    sha = gitref.write_object(lease.to_record(), cwd=hq_dir)
    gitref.set_local(host_lease.lease_ref(PREFIX), sha, cwd=hq_dir)


def _lease(host_id, *, epoch=1, ttl=600.0, label="deskmac"):
    return host_lease.HostLease(
        host_id=host_id,
        label=label,
        epoch=epoch,
        adopted_at=host_lease.now_stamp(T0),
        expires_at=host_lease.now_stamp(T0 + ttl),
    )


# ---- the decision ----------------------------------------------------------------


def test_guard_primary_lives_in_guard_py_beside_the_existing_guards():
    assert callable(guard.guard_primary)
    assert callable(guard.guard_hq_registry_write)
    assert callable(guard.guard_hub)


def test_an_unadopted_factory_is_never_gated(hq, hive, this_host):
    """No lease has ever been taken: single-host default, behavior unchanged."""
    guard.guard_primary("", cfg={})  # no raise


def test_no_hq_clone_on_this_host_is_never_gated(tmp_path, hive, this_host, monkeypatch):
    monkeypatch.setenv("BH_HQ", str(tmp_path / "absent-hq"))
    guard.guard_primary("", cfg={})  # no raise


def test_this_hosts_live_lease_is_allowed(hq, hive, this_host, monkeypatch):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(THIS_HOST))
    guard.guard_primary("", cfg={})  # no raise


def test_the_held_by_branch_renews_via_host_lease_and_hq_dir_resolved_locally(
    hq, hive, this_host, monkeypatch
):
    """Regression (bh-ytbb.16): bh-ytbb.9's ``primary_state()`` extraction moved the
    ``host_lease`` import and ``hq_dir`` computation into ``primary_state``'s own scope;
    bh-ytbb.11's renewal wiring in the ``held_by`` branch then referenced both names as if
    they were still in ``guard_primary``'s scope. Both merged clean individually — the break
    only appeared once combined (caught by ``ruff`` F821, not by any test). This calls
    ``guard_primary()`` end to end while THIS host holds the lease (exercising the exact
    ``held_by`` branch that dereferences ``host_lease``/``hq_dir``) and spies on
    ``host_lease.renew_if_due`` so the test fails on a bare ``NameError`` scope break AND on
    the renewal call being silently dropped altogether."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(THIS_HOST))

    calls: list[tuple[tuple, dict]] = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return None  # stand in for "not due yet" — no real renewal attempted

    monkeypatch.setattr(host_lease, "renew_if_due", spy)

    guard.guard_primary("", cfg={})  # must not NameError on host_lease / hq_dir

    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[:2] == ("origin", PREFIX)
    assert kwargs["host_id"] == THIS_HOST
    assert kwargs["cwd"] == hq  # guard_primary resolved the SAME hq_dir primary_state read


def test_a_foreign_live_lease_is_refused(hq, hive, this_host, monkeypatch, capsys):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    err = capsys.readouterr().err
    assert guard.PRIMARY_REFUSAL_MARKER in err


def test_the_refusal_names_the_holder_and_its_expiry(hq, hive, this_host, monkeypatch, capsys):
    """Without both, an operator is blocked with no next action."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST, label="deskmac", ttl=600.0))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    err = capsys.readouterr().err
    assert OTHER_HOST in err  # who
    assert "deskmac" in err  # its human label
    assert host_lease.now_stamp(T0 + 600.0) in err  # until when


def test_this_hosts_LAPSED_lease_still_writes_expiry_is_advisory(hq, hive, this_host, monkeypatch):
    """bh-12hev (ADR §4): time triggers reassignment, it never gates a write. A takeover moves
    the holder; a superseded writer is stopped by the epoch fence at publication."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 9999)
    _record_lease(hq, _lease(THIS_HOST, ttl=600.0))
    guard.guard_primary("", cfg={})  # no raise


def test_a_released_tombstone_is_refused(hq, hive, this_host, monkeypatch, capsys):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, host_lease.HostLease("", "", 3, "t", host_lease.now_stamp(T0)))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    assert "nobody currently holds it" in capsys.readouterr().err


def test_a_host_with_no_minted_identity_can_hold_nothing(hq, hive, monkeypatch):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    monkeypatch.setattr(host, "host_id", _raise_missing)
    _record_lease(hq, _lease(OTHER_HOST))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})


def _raise_missing():
    raise FileNotFoundError("host.yaml not minted")


# ---- bh-sks7f: the stale cache self-heals instead of locking the host out -------------


@pytest.fixture
def hq_origin(hq, tmp_path):
    """`hq` with an `origin` HQ remote, so the expired-lease path has something to refresh
    from. Without one the refresh raises RemoteUnreachable and the cached value stands."""
    origin = tmp_path / "hq-origin.git"
    _git(["init", "-q", "--bare", str(origin)], tmp_path)
    _git(["remote", "add", "origin", str(origin)], hq)
    return hq


def _publish_lease(hq_dir, lease):
    """Put `lease` at HQ (the remote), leaving the LOCAL cached ref alone."""
    res = gitref.cas(
        "origin",
        host_lease.lease_ref(PREFIX),
        lease.to_record(),
        expected=gitref.ABSENT,
        cwd=hq_dir,
    )
    assert res.ok, res.detail


def test_an_expired_cached_lease_is_refreshed_from_hq_not_believed(
    hq_origin, hive, this_host, monkeypatch, capsys
):
    """The bh-sks7f lockout, verbatim: the cached lease names a host that no longer exists,
    expired hours ago, at epoch 1 — while HQ holds a LIVE epoch-3 lease for a different host.
    The refusal must describe HQ's lease, never the dead one, and must heal the cache."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 9999)
    _record_lease(hq_origin, _lease(OTHER_HOST, epoch=1, ttl=600.0, label="wiped-host"))
    _publish_lease(hq_origin, _lease(THIRD_HOST, epoch=3, ttl=99999.0, label="beadhive-factory"))

    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    err = capsys.readouterr().err

    assert THIRD_HOST in err and "beadhive-factory" in err  # HQ's real holder
    assert OTHER_HOST not in err and "wiped-host" not in err  # never the dead one
    assert guard.SOURCE_HQ in err  # and it says where the answer came from
    # the cache is healed, so the NEXT call needs no round trip to be right
    assert host_lease.read_cached(PREFIX, cwd=hq_origin).epoch == 3


def test_an_expired_lease_nobody_holds_refuses_with_a_takeover_not_a_dead_host(
    hq_origin, hive, this_host, monkeypatch, capsys
):
    """Lazy reassignment (ADR: "the next host that wants the hive sees an expired lease") is
    handled deliberately — refused, but pointing at THIS host's adopt, never at the host that
    let the lease lapse."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 9999)
    _record_lease(hq_origin, _lease(OTHER_HOST, ttl=600.0))
    _publish_lease(hq_origin, _lease(OTHER_HOST, epoch=2, ttl=600.0))

    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    err = capsys.readouterr().err

    assert "EXPIRED" in err
    assert "host adopt" in err  # actionable HERE
    assert "run the write on the host named above" not in err  # never the unactionable remedy


def test_hq_unreachable_falls_back_to_the_cache_and_says_so(
    hq, hive, this_host, monkeypatch, capsys
):
    """No origin, so the refresh fails. Refusing on the cached value is still correct — but the
    refusal must not present it as current fact (defect A)."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 9999)
    _record_lease(hq, _lease(OTHER_HOST, ttl=600.0))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    assert guard.SOURCE_CACHED_OFFLINE in capsys.readouterr().err


def test_a_live_foreign_lease_is_still_decided_offline(hq_origin, hive, this_host, monkeypatch):
    """Amendment 1 §4 is not weakened: the split-brain window still fails closed with NO round
    trip. Any network read here would raise, because the remote is removed first."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq_origin, _lease(OTHER_HOST))
    _git(["remote", "remove", "origin"], hq_origin)
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})  # refused from the cache alone


def test_a_cached_lease_hq_no_longer_has_at_all_stops_gating(
    hq_origin, hive, this_host, monkeypatch
):
    """An absent HQ lease is "unconfigured", not "someone else's" (guard_primary's own rule) —
    so a cached leftover for a hive nobody adopts any more must not gate forever."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 9999)
    _record_lease(hq_origin, _lease(OTHER_HOST, ttl=600.0))
    guard.guard_primary("", cfg={})  # no raise
    assert host_lease.read_cached(PREFIX, cwd=hq_origin) is None  # and the leftover is dropped


def test_an_unresolvable_hive_is_not_this_guards_error_to_raise(hq, monkeypatch):
    def boom(*_a, **_k):
        raise typer.Exit(1)  # what ``registry.resolve_hive`` raises for an unknown hive

    monkeypatch.setattr(registry, "hive_dir_for", boom)
    guard.guard_primary("nope", cfg={})  # no raise: hive resolution errors belong to the verb


# ---- which verbs are gated ---------------------------------------------------------


def _gated_calls(monkeypatch):
    """Record every guard_capability call a verb makes, and stop the verb right there."""
    calls: list[str] = []
    capabilities: list[str] = []

    class _Stop(Exception):
        pass

    def spy(capability, hive="", *, cfg=None, verb=""):
        calls.append(verb)
        capabilities.append(capability)
        raise _Stop

    monkeypatch.setattr(guard, "guard_capability", spy)
    monkeypatch.setattr(work.guard, "guard_capability", spy)
    monkeypatch.setattr(plan.guard, "guard_capability", spy)
    return calls, capabilities, _Stop


@pytest.mark.parametrize(
    ("verb", "capability", "call"),
    [
        ("work assign", "claim", lambda: work.assign(bead="tt-1", to="dev/x", hive="h")),
        ("work claim", "claim", lambda: work.claim(bead="tt-1", hive="h")),
        ("work submit", "publish", lambda: work.submit(bead="tt-1", hive="h")),
        ("work merge", "publish", lambda: work.merge(bead="tt-1", hive="h")),
        # `finish` is a publish verb (ADR section 1), gated like `merge --molecule` (bh-ktyvw6).
        ("work finish", "publish", lambda: work.finish(epic="tt-1", hive="h")),
    ],
)
def test_each_write_verb_calls_guard_capability(verb, capability, call, monkeypatch):
    calls, asked, stop = _gated_calls(monkeypatch)
    monkeypatch.setattr(work.config, "load", lambda: {})
    monkeypatch.setattr(work.otel, "set_bead", lambda *_a, **_k: None)
    with pytest.raises(stop):
        call()
    assert calls == [verb]
    assert asked == [capability]


def test_plan_file_calls_guard_capability_author(tmp_path, monkeypatch):
    """The non-obvious, most important one: filing a molecule from a follower is the
    beads#4796 trigger, not an edge case."""
    calls, capabilities, stop = _gated_calls(monkeypatch)
    spec = tmp_path / "m.yaml"
    spec.write_text("x")
    monkeypatch.setattr(plan.config, "load", lambda: {})
    monkeypatch.setattr(plan.registry, "hive_dir_for", lambda *_a: tmp_path)
    monkeypatch.setattr(plan.molecule, "load_spec", lambda _s: {"epic": {}, "issues": []})
    monkeypatch.setattr(plan.molecule, "validate_or_raise", lambda *_a, **_k: None)
    with pytest.raises(stop):
        plan.file(spec=str(spec), dry_run=False, save="", hive="h")
    assert calls == ["plan file"]
    assert capabilities == ["author"]


def test_plan_approve_calls_guard_capability_author(tmp_path, monkeypatch):
    """Approving a kickoff writes the hive's data: gated as `author` (ADR section 1)."""
    calls, capabilities, stop = _gated_calls(monkeypatch)
    monkeypatch.setattr(plan.config, "load", lambda: {})
    monkeypatch.setattr(plan.registry, "hive_dir_for", lambda *_a: tmp_path)
    with pytest.raises(stop):
        plan.approve(epic="tt-1", hive="h")
    assert calls == ["plan approve"]
    assert capabilities == ["author"]


def test_plan_file_dry_run_is_not_gated(tmp_path, monkeypatch, capsys):
    """--dry-run creates nothing, so it stays a read."""
    calls, _capabilities, _stop = _gated_calls(monkeypatch)
    spec = tmp_path / "m.yaml"
    spec.write_text("x")
    monkeypatch.setattr(plan.config, "load", lambda: {})
    monkeypatch.setattr(plan.registry, "hive_dir_for", lambda *_a: tmp_path)
    monkeypatch.setattr(plan.molecule, "load_spec", lambda _s: {"epic": {}, "issues": []})
    monkeypatch.setattr(plan.molecule, "validate_or_raise", lambda *_a, **_k: None)
    monkeypatch.setattr(plan, "_preview", lambda *_a, **_k: None)
    plan.file(spec=str(spec), dry_run=True, save="", hive="h")
    assert calls == []


# Every ungated read verb -> the callable that implements it. `list` is `list_` (the builtin
# would be shadowed) and `sync` is the top-level `bh sync`, not a `bh work` subcommand — both
# spelled out so no read verb can silently drop out of this check as a skip.
_READ_IMPLS = {
    "ready": work.ready,
    "list": work.list_,
    "show": work.show,
    "brief": work.brief,
    "issue": work.issue,
    "review": work.review,
    "sync": cli.sync_cmd,
}


def test_every_ungated_read_verb_has_an_implementation_under_test():
    assert set(_READ_IMPLS) == set(guard.UNGATED_READ_VERBS)


@pytest.mark.parametrize("verb", sorted(_READ_IMPLS))
def test_read_verbs_are_never_gated(verb, hq, hive, this_host, monkeypatch):
    """A foreign lease blocks nothing a read verb does — the guard is not on their path at
    all. Asserted structurally: no read verb's source names guard_primary."""
    import inspect

    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    source = inspect.getsource(_READ_IMPLS[verb])
    assert "guard_primary" not in source
    assert "guard_capability" not in source


def test_reads_still_work_under_a_foreign_lease(hq, hive, this_host, monkeypatch):
    """End-to-end statement of "looking is always safe": the same state that refuses a write
    leaves a read untouched."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    # a read path consults the lease not at all
    assert host_lease.read_cached(PREFIX, cwd=config.hq_dir()).host_id == OTHER_HOST


# ---- bh-r8el: distinguishable from the pre-existing close failure --------------------


def test_the_lease_refusal_and_bd_close_failure_share_no_marker(
    hq, hive, this_host, monkeypatch, capsys
):
    """bh-r8el (fixed via `work_logic.close_merged` — merge now retries the close as the
    bead's own assignee, so `bd close`'s "cannot close: assignee is dev/X, actor is <human>"
    refusal is no longer the common case): the lease refusal must stay structurally
    distinguishable from that close-failure text regardless, since a genuinely un-closable bead
    (no assignee, or a pinned issue) can still surface it after the `--force` fallback."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    refusal = capsys.readouterr().err

    # structurally different text, in both directions
    assert guard.PRIMARY_REFUSAL_MARKER in refusal
    assert guard.PRIMARY_REFUSAL_MARKER not in BD_CLOSE_FAILURE
    assert "cannot close" not in refusal
    assert "assignee is" not in refusal
    assert "actor is" not in refusal
    # and the remedies they point at are different
    assert "Adopt this hive" in refusal
    assert "--force" not in refusal  # the lease refusal never suggests bd's close escape hatch


def test_the_two_failures_are_different_exception_types(hq, hive, this_host, monkeypatch):
    """The close failure (bh-r8el/bh-3nuo) is now a CONDITIONAL typer.Exit raised AFTER the
    merge already landed — `work_logic.close_merged` retries the close as the bead's own
    assignee, then as `--force`, and only when BOTH still fail does `_merge_bead` raise; the
    lease refusal is a typer.Exit raised BEFORE the merge ever starts. Disjoint timing — one
    fires before anything is touched, the other only after a merge nothing can undo — so they
    cannot be caught, reported, or retried by the same handler."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    import inspect

    merge_facade = inspect.getsource(work._merge_bead)
    merge_src = inspect.getsource(work_merge.impl__merge_bead)
    assert "work_merge.impl__merge_bead" in merge_facade
    close_src = inspect.getsource(work_logic.close_merged)
    assert "bd_cli.routes(main).issue_close" in close_src  # the close route lives in close_merged
    assert "work_logic.close_merged" in merge_src  # _merge_bead delegates, doesn't inline it
    assert "guard_primary" not in merge_src  # the gate is up front, not around the close
    assert "guard_primary" not in close_src


def test_guard_primary_never_fires_on_the_bd_close_force_retry(hq, hive, this_host, monkeypatch):
    """The operator's post-merge `bd close --force` is bookkeeping on a merge that already
    succeeded. It must never be blocked by the lease gate — so the bd passthrough guard does
    not consult guard_primary, and a foreign lease leaves it untouched."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))

    fired: list[str] = []
    real = guard.guard_primary

    def spy(*a, **kw):
        fired.append("primary")
        return real(*a, **kw)

    monkeypatch.setattr(guard, "guard_primary", spy)
    guard.guard_bd(["close", "tt-1", "--force"], actor="brian")  # no raise
    guard.guard_bd(["close", "tt-1", "--force", "--reason", "merged"], actor="dev/lease")
    assert fired == []


def test_the_gate_sits_before_the_merge_not_around_its_close(monkeypatch):
    """Placement, asserted on the source: one gate up front. If it ever moved to wrap the
    close, a merge that already landed would become un-cleanable."""
    import inspect

    facade = inspect.getsource(work.merge)
    src = inspect.getsource(work_merge.impl_merge)
    assert "work_merge.impl_merge" in facade
    gate_at = src.index('api.guard.guard_capability("publish"')
    slot_at = src.index("api.work_group.merge_group")
    assert gate_at < slot_at


# ---- the `bh bd` passthrough's own gate (bh-edvs) --------------------------------------
#
# `bh work claim` refuses when this host is not the leased primary; `bh bd update --claim` —
# the same write, through the passthrough — did not. These pin the classification (which verbs
# are writes), the decision (same predicate, same refusal text) and the fan-out contract
# (refuse THIS hive, still run the rest).


@pytest.mark.parametrize(
    "args",
    [
        ["list"],
        ["ready"],
        ["show", "tt-1"],
        ["status"],
        ["query", "status=open"],
        ["export"],
        ["dep", "list", "tt-1"],
        ["-C", "/somewhere", "list"],  # global flags skipped when finding the verb
        [],  # bare `bh bd`: prints help, writes nothing
        ["--help"],
    ],
)
def test_passthrough_read_verbs_are_never_gated(args, hq, hive, this_host, monkeypatch, tmp_path):
    """Reads stay ungated even while a FOREIGN host holds the lease — the same rule
    `guard_primary` follows for `bh work`'s own read verbs."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    assert guard.bd_write_refusal(args, tmp_path / "hive", cfg={}) == ""


@pytest.mark.parametrize(
    "args",
    [
        ["update", "tt-1", "--claim"],
        # a PARENTED create — still gated, and still the beads#4796 trigger. The bare
        # `create` that used to sit here is now the intake tier (bh-lkbas); it has its own
        # tests below, asserting the opposite.
        ["create", "--parent", "tt-1", "--title", "x"],
        ["close", "tt-1"],
        ["dep", "add", "tt-1", "tt-2"],  # a read verb's WRITING subcommand
        ["some-verb-bd-grows-later"],  # unknown ⇒ treated as a write (fail-closed)
    ],
)
def test_write_verbs_are_refused_when_another_host_holds_the_lease(
    args, hq, hive, this_host, monkeypatch, tmp_path
):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))

    refusal = guard.bd_write_refusal(args, tmp_path / "hive", cfg={})

    assert guard.PRIMARY_REFUSAL_MARKER in refusal
    assert BD_CLOSE_FAILURE not in refusal  # still distinguishable from bd's own close failure


def test_an_unadopted_factory_never_gates_the_passthrough(hq, hive, this_host, tmp_path):
    """Single-host default: the passthrough behaves exactly as it did before this gate."""
    assert guard.bd_write_refusal(["update", "tt-1", "--claim"], tmp_path / "hive", cfg={}) == ""


def test_this_hosts_own_live_lease_allows_the_write(hq, hive, this_host, monkeypatch, tmp_path):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(THIS_HOST))
    assert guard.bd_write_refusal(["update", "tt-1", "--claim"], tmp_path / "hive", cfg={}) == ""


def test_the_refusal_is_returned_not_raised_so_a_fanout_can_continue(
    hq, hive, this_host, monkeypatch, tmp_path
):
    """`route.fan_out` turns a non-zero per-target result into "this hive failed, the rest
    still ran"; a raise would abort the whole fleet-wide passthrough at the first foreign
    lease. The single-target case still exits 1, because fan_out propagates the code."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))

    result = guard.bd_write_refusal(["close", "tt-1"], tmp_path / "hive", cfg={})

    assert isinstance(result, str) and result  # returned, not raised


def test_the_passthrough_returns_one_and_never_runs_bd_when_refused(
    hq, hive, this_host, monkeypatch, tmp_path
):
    """End to end through `bd._run_one`: a refused write must not reach the bd subprocess."""
    from beadhive import bd as bd_mod

    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    ran: list[list] = []
    monkeypatch.setattr(bd_mod, "_run", lambda *a, **k: ran.append(a) or _Result(0))

    assert bd_mod._run_one(["close", "tt-1"], tmp_path / "hive", {}) == 1
    assert ran == [], "bd was invoked despite the refusal"


class _Result:
    def __init__(self, returncode):
        self.returncode = returncode


def test_an_empty_cfg_loads_config_rather_than_silently_allowing(
    hq, hive, this_host, monkeypatch, tmp_path
):
    """Regression for a hole found while writing this bead: `bd.passthrough` passes cfg={} in
    cwd mode — the COMMON case — and an empty cfg resolves no hive, so `primary_state` returns
    None and every write is allowed. A gate that is off for the default invocation is worse
    than no gate, because it reads as protection. Reads must still skip the load."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    loads: list[int] = []
    monkeypatch.setattr(config, "load", lambda: loads.append(1) or {})

    assert guard.bd_write_refusal(["close", "tt-1"], tmp_path / "hive", cfg={}) != ""
    assert loads, "an empty cfg must be resolved, not treated as 'nothing is registered'"

    loads.clear()
    assert guard.bd_write_refusal(["list"], tmp_path / "hive", cfg={}) == ""
    assert not loads, "reads must not pay for a config load"


# ---- bh-lkbas: the intake tier — filing is not executing -----------------------
#
# The operator's case: an executor VM is the long-lived owner of EXECUTING work for a hive,
# while a laptop still files bugs and feature requests against it. Before this, write
# permission was binary per hive — a host that could file could also merge and `plan file`.
#
# The soundness argument this rests on (and it is the whole bead): the lease serializes writes
# because of beads#4796, which is a CHILD-ID COUNTER collision — `bd create --parent <epic>`
# on two hosts allocates the same child id. A parentless create mints a random top-level id,
# so concurrent filing yields different ids and merges additively. The hazard is not present.


@pytest.mark.parametrize(
    "args",
    [
        ["create", "--title", "a bug"],
        ["create", "-t", "bug", "--title", "x", "--priority", "2"],
        ["--actor", "someone", "create", "--title", "leading global flags"],
    ],
)
def test_filing_a_standalone_bead_needs_no_lease(hq, hive, this_host, monkeypatch, args):
    """The motivating case: a laptop that holds no lease files a bug against a hive whose
    executor is elsewhere."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))  # someone ELSE holds it, live
    assert guard.bd_write_refusal(args, hq / "x", cfg={}) == ""


@pytest.mark.parametrize(
    "args",
    [
        ["create", "--parent", "tt-1", "--title", "child"],
        ["create", "--parent=tt-1", "--title", "child"],
        ["create", "--id", "tt-99", "--title", "explicit"],
        ["create", "--id=tt-99", "--title", "explicit"],
    ],
)
def test_a_create_that_CAN_collide_is_still_gated(hq, hive, this_host, monkeypatch, args):
    """--parent is literally the beads#4796 trigger; --id is an operator-chosen collision.
    Neither is intake, and the tier must not become a hole they fit through."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    assert guard.bd_write_refusal(args, hq / "x", cfg={}) != ""


@pytest.mark.parametrize(
    "args",
    [
        ["update", "tt-1", "--claim"],
        ["close", "tt-1"],
        ["dep", "add", "tt-1", "tt-2"],
        ["label", "add", "tt-1", "x"],
    ],
)
def test_every_other_write_is_unchanged(hq, hive, this_host, monkeypatch, args):
    """The tier is one operation shape wide. Mutating an EXISTING bead is still the lease
    holder's alone — that is the etiquette bh-vmdq.6 recorded, now actually enforced."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    assert guard.bd_write_refusal(args, hq / "x", cfg={}) != ""


def test_intake_is_classified_without_touching_the_lease_at_all():
    """`is_intake_create` is a pure predicate over argv — no config load, no HQ read, no ref
    lookup. The filing path must not pay for a gate it is exempt from."""
    assert guard.is_intake_create(["create", "--title", "x"])
    assert not guard.is_intake_create(["create", "--parent", "tt-1"])
    assert not guard.is_intake_create(["update", "tt-1"])
    assert not guard.is_intake_create([])


# ---- bh-tfapu: reads are free; unmanaged publication bypasses the fence -------


@pytest.mark.parametrize(
    "args",
    [
        ["dolt", "pull"],  # EVERY host, viewer included, must reach the current view
        ["dolt", "fetch"],
        ["dolt", "status"],
        ["dolt", "remote", "list"],
    ],
)
def test_reading_the_store_needs_no_lease(hq, hive, this_host, monkeypatch, args):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))  # another host holds it, live
    assert guard.bd_write_refusal(args, hq / "x", cfg={}) == ""


@pytest.mark.parametrize(
    "args",
    [
        ["dolt", "push"],
        ["dolt", "--remote", "origin", "push"],
        ["sync"],
        ["federation", "sync"],
        ["sql", "CALL DOLT_PUSH('origin')"],
    ],
)
@pytest.mark.parametrize("holder", [THIS_HOST, OTHER_HOST])
def test_direct_store_publish_is_refused_for_every_host(
    hq, hive, this_host, monkeypatch, args, holder
):
    """Passthrough never uses Engine.push_state's remote reservation. Even a primary must use
    the managed publish surface; local lease identity cannot confer false authority."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(holder))
    refusal = guard.bd_write_refusal(args, hq / "x", cfg={})
    assert "refused" in refusal
    assert "bh hive sync remotes --push" in refusal
    assert "raw `bd dolt push`" in refusal


@pytest.mark.parametrize(
    "args", [["dolt", "remote", "add", "origin", "url"], ["dolt", "remote", "remove", "origin"]]
)
def test_repointing_the_remote_is_still_gated(hq, hive, this_host, monkeypatch, args):
    """`remote add`/`remove` change where a later push LANDS. That is configuration, not sync,
    and `bh hq init` owns remote wiring."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    assert guard.bd_write_refusal(args, hq / "x", cfg={}) != ""


def test_intake_may_be_local_but_must_publish_through_managed_sync(
    hq, hive, this_host, monkeypatch
):
    """A follower may still file an additive top-level bead, but direct publication cannot
    outrank the epoch fence. The current primary publishes it through the managed surface."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    assert guard.bd_write_refusal(["create", "--title", "a bug"], hq / "x", cfg={}) == ""
    assert "bh hive sync remotes --push" in guard.bd_write_refusal(
        ["dolt", "push"], hq / "x", cfg={}
    )


def test_authoring_verbs_did_not_get_swept_up_in_the_sync_exemption(
    hq, hive, this_host, monkeypatch
):
    """The exemption is about MOVING the store. Anything that writes a bead's content still
    needs the lease — that constraint is what makes a follower push safe in the first place,
    so weakening it here would saw off the branch the argument sits on."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    for args in (["update", "tt-1", "--claim"], ["close", "tt-1"], ["dep", "add", "tt-1", "tt-2"]):
        assert guard.bd_write_refusal(args, hq / "x", cfg={}) != "", args


# ---- bh-1pg77: the observed not-primary case, pinned as a regression --------------------
#
# bh-1pg77 was filed against a `bh bd create` that succeeded while this host was not primary.
# Both cited beads (bh-y85rj, bh-f3blt) were BARE top-level creates — no `--parent`, no
# `--id` — which is exactly the intake tier `test_filing_a_standalone_bead_needs_no_lease`
# already covers above: bh-lkbas carved that shape out deliberately, before bh-1pg77 was
# filed, because it cannot collide across hosts. That exemption is intentional and stays.
#
# What genuinely regressed the observation's point is a create that CAN collide (`--parent`,
# the same beads#4796 trigger `plan file` guards against) — pin that alongside the read side,
# so the exact pairing bh-1pg77 asks for (write refused, read allowed) has one dedicated test.
def test_bh_1pg77_not_primary_collidable_create_refused_list_allowed(
    hq, hive, this_host, monkeypatch
):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    assert (
        guard.bd_write_refusal(["create", "--parent", "tt-1", "--title", "child"], hq / "x", cfg={})
        != ""
    )
    assert guard.bd_write_refusal(["list"], hq / "x", cfg={}) == ""


# ---- hq.sql.liveness: signed (bh-7y6b2) ------------------------------------------------
# A SQL frame's write gate reads the authenticated holder lease. In signed liveness mode the
# reader marks its expiry advisory, so a holder whose expires_at lapsed hours ago keeps
# writing; and the opportunistic renewal makes no receiver round trip at all.


@pytest.fixture
def sql_frame(hive, this_host, monkeypatch):
    from beadhive import frame_eligibility, hq_control_plane
    from beadhive.hq_control_plane import SqlControlPlane

    published = []
    monkeypatch.setattr(
        SqlControlPlane, "publish_hive_lease", lambda *a, **k: published.append(("publish", a))
    )
    monkeypatch.setattr(
        SqlControlPlane, "propose_hive_lease", lambda *a, **k: published.append(("propose", a))
    )
    monkeypatch.setattr(host, "sql_hq_selected", lambda: True)
    monkeypatch.setattr(
        frame_eligibility,
        "require_intake",
        lambda *a, **k: frame_eligibility.EligibilityDecision(()),
    )
    monkeypatch.delenv("BH_HQ_SQL_LIVENESS", raising=False)
    # The refusal branch's HQ re-read is out of scope here; decide from the read lease.
    monkeypatch.setattr(guard, "_refresh_expired", lambda _prefix, lease: (lease, "fixture"))
    state = {}

    def select(liveness, lease):
        state["lease"] = lease
        state["plane"] = SqlControlPlane({"liveness": liveness})
        # The authenticated holder read is the reader's job (unit-tested in
        # test_hq_sql_signed_liveness.py); here it returns the lease under test.
        state["plane"].read_hive_lease = lambda prefix, holder_identity=None: state["lease"]

    monkeypatch.setattr(hq_control_plane, "control_plane", lambda *_a, **_k: state["plane"])
    return select, published


def _lapsed(host_id, *, advisory):
    # expires_at three hours in the past; same five-field record either way.
    return host_lease.HostLease(
        host_id=host_id,
        label="frame",
        epoch=5,
        adopted_at=host_lease.now_stamp(T0 - 4 * 3600),
        expires_at=host_lease.now_stamp(T0 - 3 * 3600),
        advisory_expiry=advisory,
    )


def test_signed_mode_holder_with_lease_three_hours_past_may_write(sql_frame, monkeypatch):
    select, published = sql_frame
    monkeypatch.setattr(host_lease.time, "time", lambda: T0)
    lease = _lapsed(THIS_HOST, advisory=True)
    select("signed", lease)
    guard.guard_primary("", cfg={})  # no raise
    assert published == []  # zero publish_hive_lease / propose: no receiver round trip
    assert lease.epoch == 5


def test_signed_mode_env_override_alone_skips_renewal(sql_frame, monkeypatch):
    select, published = sql_frame
    monkeypatch.setattr(host_lease.time, "time", lambda: T0)
    select("receiver", _lapsed(THIS_HOST, advisory=True))
    monkeypatch.setenv("BH_HQ_SQL_LIVENESS", "signed")
    guard.guard_primary("", cfg={})
    assert published == []


def test_default_mode_allows_the_same_lapsed_holder_lease_expiry_is_advisory(
    sql_frame, monkeypatch
):
    """bh-12hev: expiry is advisory in every HQ mode, not only under signed liveness."""
    select, _published = sql_frame
    monkeypatch.setattr(host_lease.time, "time", lambda: T0)
    select("receiver", _lapsed(THIS_HOST, advisory=False))
    guard.guard_primary("", cfg={})  # no raise: a lapsed hint never refuses the holder


@pytest.mark.parametrize("liveness", ["receiver", "signed"])
@pytest.mark.parametrize("holder", ["", OTHER_HOST])
def test_tombstone_and_foreign_holder_refused_in_both_modes(
    sql_frame, monkeypatch, liveness, holder
):
    select, published = sql_frame
    monkeypatch.setattr(host_lease.time, "time", lambda: T0)
    select(liveness, _lapsed(holder, advisory=liveness == "signed"))
    with pytest.raises(typer.Exit):
        guard.guard_primary("", cfg={})
    assert published == []
