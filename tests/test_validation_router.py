"""The pure validation router (routing ADR D4-D6, D8; failure-mode rows 3, 4, 5, 32, 33)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from beadhive.modules.config.contracts import ValidationRoutingConfig
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.trust_policy import _shard_verdicts_check
from beadhive.modules.work.application.validation_routing import (
    Durations,
    NoRoute,
    Observation,
    RecipeUnavailable,
    Route,
    RouteJob,
    aggregate_key,
    expand_recipe,
    is_shardable,
    jobs_for,
    reachable_columns,
    route,
    shardable_keys,
    sharded_keys,
    static_problems,
)
from beadhive.modules.work.contracts.remote_backend import (
    RemoteVerdict,
    RunRef,
    reconcile_shards,
)
from beadhive.modules.work.contracts.trust_seam import AdvisoryOnly, BackendEntry, RemoteResult
from beadhive.modules.work.domain.advisory_verdict import (
    NON_PYTEST_KEYS,
    counts_problem,
    parse_advisory_verdict,
)
from beadhive.modules.work.domain.landing_boundary import COLUMNS, landing_boundary
from beadhive.modules.work.domain.remote_validation import (
    KeyRequest,
    RemoteRequest,
    parse_artifact_name,
)

TREE = "a" * 40
COMMIT = "b" * 40
CONTAINER = "refs/heads/wt/bead/epic/bh-x"
BEAD = "refs/heads/wt/bead/issue/bh-y"
BATCH = "refs/heads/wt/batch/g"


class FakeTrust:
    """Counts exactly the (entry name, key, column) triples it is given, plus every local."""

    def __init__(self, *accepted: tuple[str, str, str]) -> None:
        self.accepted = set(accepted)
        self.asked: list[tuple[str, str, str]] = []

    def counts(self, entry: BackendEntry, key: str, boundary: str) -> bool:
        self.asked.append((entry.name, key, boundary))
        return entry.type == "local" or (entry.name, key, boundary) in self.accepted

    def attest(self, *args, **kwargs):  # pragma: no cover - never called by the router
        raise AssertionError("the router never attests")


class AcceptsAll(FakeTrust):
    def counts(self, entry, key, boundary):
        return True


def table(*entries: dict, **top) -> ValidationRoutingConfig:
    return ValidationRoutingConfig.model_validate(
        {"enabled": True, "backends": list(entries), **top}
    )


def local(name="loc", **kw) -> dict:
    return {"name": name, "type": "local", **kw}


def gh(name="gh", **kw) -> dict:
    kw.setdefault("repository", "o/r")
    kw.setdefault("dispatch", "main-with-input")
    return {"name": name, "type": "gh-actions", **kw}


def job(key="unit", boundary="submit", **kw) -> RouteJob:
    return RouteJob(key=key, boundary=boundary, **kw)


def go(t, j=None, *, trust=None, obs=None, durations=None):
    return route(
        j or job(),
        t,
        obs or Observation(),
        trust if trust is not None else FakeTrust(),
        durations or Durations(),
    )


# --- D4 landing_boundary rows 1-7 (the router's input) --------------------------------------


@pytest.mark.parametrize(
    ("phase", "target", "integration", "column"),
    [
        ("check", None, "main", "finish"),  # 1: no target
        ("check", "refs/tags/v1", "main", "finish"),
        ("check", BEAD, "refs/tags/main", "finish"),  # 1: integration not establishable
        ("merge", "main", "main", "finish"),  # 2
        ("merge", "refs/heads/main", "main", "finish"),
        ("merge", "main", "refs/heads/main", "finish"),
        ("merge", None, "refs/heads/main", "finish"),
        ("union", "main", "main", "finish"),
        ("check", BEAD, "main", "submit"),  # 3
        ("review", BEAD, "main", "submit"),
        ("submit", BATCH, "main", "submit"),
        ("merge", CONTAINER, "main", "merge"),  # 4
        ("molecule", CONTAINER, "main", "molecule"),  # 5
        ("union", CONTAINER, "main", "union"),  # 6
        ("postland", CONTAINER, "main", "postland"),
        ("merge", BEAD, "main", "finish"),  # 7
        ("review", CONTAINER, "main", "finish"),
        ("submit", CONTAINER, "main", "finish"),
        ("release", CONTAINER, "main", "finish"),
        ("push-main", "main", "main", "finish"),
    ],
)
def test_d4_landing_boundary_rows(phase, target, integration, column):
    assert landing_boundary(phase, target, integration) == column


SHA1 = "c" * 40
SHA256 = "d" * 64


@pytest.mark.parametrize(
    ("phase", "target", "integration", "candidate", "column"),
    [
        ("molecule", "main", "main", SHA1, "finish-exact"),  # 1a
        ("molecule", "refs/heads/main", "main", SHA256, "finish-exact"),
        ("molecule", "main", "refs/heads/main", SHA1, "finish-exact"),
        ("merge", "main", "main", SHA1, "finish"),  # 1b: another phase
        ("postland", "main", "main", SHA1, "finish"),
        ("molecule", CONTAINER, "main", SHA1, "finish"),  # 1b: a container target
        ("molecule", BEAD, "main", SHA1, "finish"),  # 1b: a bead branch
        ("molecule", "main", "main", "c" * 39, "finish"),  # 1b: not an object id
        ("molecule", "main", "main", "C" * 40, "finish"),
        ("molecule", "main", "main", "main", "finish"),
        ("molecule", "main", "main", "", "finish"),
        ("molecule", None, "main", SHA1, "finish"),  # row 1 still first
        ("molecule", "main", "refs/tags/main", SHA1, "finish"),
        ("molecule", "main", "main", None, "finish"),  # no candidate: row 2
        ("molecule", CONTAINER, "main", None, "molecule"),  # no candidate: row 5, unchanged
    ],
)
def test_finish_exact_candidate_rows(phase, target, integration, candidate, column):
    assert landing_boundary(phase, target, integration, candidate=candidate) == column


def test_a_none_candidate_is_every_pre_existing_row():
    from beadhive.modules.work.domain.landing_boundary import COLUMNS as ALL

    for phase in ("check", "review", "submit", "merge", "molecule", "union", "postland", "x"):
        for target in ("main", None, CONTAINER, BEAD, BATCH, "refs/tags/v1"):
            assert landing_boundary(phase, target, "main", candidate=None) == landing_boundary(
                phase, target, "main"
            )
            assert landing_boundary(phase, target, "main") in ALL
            assert landing_boundary(phase, target, "main") != "finish-exact"


def test_columns_config_and_router_order_agree():
    from beadhive.modules.config import contracts
    from beadhive.modules.work.application.validation_routing import COLUMN_ORDER

    assert tuple(contracts.LANDING_COLUMNS) == tuple(COLUMNS)
    assert tuple(COLUMN_ORDER) == tuple(COLUMNS)  # fails when any Column lacks an order slot
    assert set(contracts.TRUST_ACCEPT_COLUMNS) == {
        "submit",
        "merge",
        "finish",
        "finish-exact",
        "release-exact",
    }


@pytest.mark.parametrize("integration", ["main", "refs/heads/main"])
@pytest.mark.parametrize("target", ["main", "refs/heads/main", None])
def test_row4_merge_onto_main_never_routes_to_a_remote_that_accepts_at_merge(target, integration):
    """Failure row 4: phase merge onto the integration branch is `finish`, so a remote entry
    that accepts at `merge` is never given the gate key."""
    column = landing_boundary("merge", target, integration)
    assert column == "finish"
    trust = FakeTrust(("gh", "unit", "merge"))
    decision = go(table(gh(), local()), job(boundary=column), trust=trust)
    assert isinstance(decision, Route)
    assert decision.backend.name == "loc"


@pytest.mark.parametrize(
    "target",
    [BEAD, "refs/heads/feature", "refs/tags/v1", "refs/remotes/origin/main", "a" * 40, None],
)
def test_row32_target_outside_the_allow_list_gives_no_remote_gate_key(target):
    column = landing_boundary("merge", target, "main")
    assert column == "finish"
    trust = FakeTrust(*[("gh", "unit", c) for c in COLUMNS if c != "finish"])
    decision = go(table(gh(), local()), job(boundary=column), trust=trust)
    assert decision.backend.name == "loc"


def test_row32_review_of_an_epic_container_is_finish():
    column = landing_boundary("review", CONTAINER, "main")
    assert column == "finish"
    decision = go(
        table(gh(), local()),
        job(boundary=column),
        trust=FakeTrust(("gh", "unit", "submit"), ("gh", "unit", "merge")),
    )
    assert decision.backend.name == "loc"


def test_row32_main_and_full_main_are_one_target_as_target_and_integration():
    for target in ("main", "refs/heads/main"):
        for integration in ("main", "refs/heads/main"):
            assert landing_boundary("merge", target, integration) == "finish"


def test_counts_true_for_a_local_entry_in_pr_and_loose_hives():
    """D4/D10: the seam answers true for `local` at every column whatever the trust says;
    the router relies on it, so a `local` entry takes every key in every hive."""
    policy = AdvisoryOnly()
    for column in COLUMNS:
        assert policy.counts(BackendEntry.local("loc"), "unit", column) is True
        decision = go(table(local()), job(boundary=column), trust=policy)
        assert isinstance(decision, Route) and decision.backend.name == "loc"


def test_row33_a_policy_that_counts_no_remote_still_routes_every_key_local():
    """Failure row 33 (pr / loose hive): counts false for every remote, true for local."""

    class NoRemote(FakeTrust):
        def counts(self, entry, key, boundary):
            return entry.type == "local"

    for column in COLUMNS:
        decision = go(table(gh(), local()), job(boundary=column), trust=NoRemote())
        assert decision.backend.name == "loc"
        assert decision.shadow is not None and decision.shadow.name == "gh"


# --- priority order, accepts, skip reasons -------------------------------------------------


def test_first_enabled_entry_in_priority_order_takes_the_key():
    t = table(local("a"), local("b"))
    assert go(t).backend.name == "a"


def test_disabled_entries_are_skipped_silently():
    t = table(local("a", enabled=False), local("b"))
    decision = go(t)
    assert decision.backend.name == "b" and decision.skipped == ()


def test_remote_counts_first_when_trust_accepts_the_column():
    t = table(gh(), local())
    decision = go(t, trust=FakeTrust(("gh", "unit", "submit")))
    assert decision.backend.name == "gh"
    assert decision.shadow is None
    assert decision.shards == 1


def test_accepts_keys_filters():
    t = table(local("a", accepts={"keys": ["lint"]}), local("b"))
    decision = go(t, job(key="unit"))
    assert decision.backend.name == "b"
    assert decision.skipped[0].name == "a"
    assert go(t, job(key="lint")).backend.name == "a"


def test_excluded_names_are_skipped():
    t = table(gh(), local())
    decision = go(t, job(excluded=frozenset({"gh"})), trust=FakeTrust(("gh", "unit", "submit")))
    assert decision.backend.name == "loc"


def test_max_expected_s_uses_history_then_declared_then_unknown():
    t = table(local("fast", accepts={"max_expected_s": 120}), local("any"))
    j = job(cmd_hash="0123456789abcdef")
    assert go(t, j, durations=Durations(history={"0123456789abcdef": 60})).backend.name == "fast"
    assert go(t, j, durations=Durations(history={"0123456789abcdef": 461})).backend.name == "any"
    # history wins over declared
    both = Durations(history={"0123456789abcdef": 461}, declared={"unit": 10})
    assert go(t, j, durations=both).backend.name == "any"
    # declared when there is no history
    assert go(t, j, durations=Durations(declared={"unit": 10})).backend.name == "fast"
    # unknown skips by default (never a seed table) ...
    unknown = go(t, j, durations=Durations())
    assert unknown.backend.name == "any"
    assert "unknown" in unknown.skipped[0].reason
    # ... and matches with unknown_duration: match
    t2 = table(local("fast", accepts={"max_expected_s": 120, "unknown_duration": "match"}))
    assert go(t2, j).backend.name == "fast"


def test_unhealthy_entry_is_skipped_with_its_reason():
    t = table(local("a"), local("b"))
    decision = go(t, obs=Observation(unhealthy={"a": "cooldown"}))
    assert decision.backend.name == "b"
    assert decision.skipped[0].reason == "cooldown"


def test_remote_at_capacity_is_skipped_not_queued():
    t = table(gh(max_parallel=2), local())
    trust = FakeTrust(("gh", "unit", "submit"))
    assert go(t, trust=trust, obs=Observation(in_flight={"gh": 1})).backend.name == "gh"
    full = go(t, trust=trust, obs=Observation(in_flight={"gh": 2}))
    assert full.backend.name == "loc"
    assert full.skipped[0].reason == "at capacity 2/2 (the key needs 1)"


def test_a_local_entry_at_max_queued_names_its_load_and_limit():
    t = table(local("a", max_queued=2), local("b"))
    decision = go(t, obs=Observation(in_flight={"a": 2}))
    assert decision.backend.name == "b"
    assert decision.skipped[0].reason == "at capacity 2/2"


def test_sharded_key_charges_shards_plus_collect():
    t = table(gh(max_parallel=4, shards={"unit": 4}), local())
    entry = t.backends[0]
    assert jobs_for(entry, "unit") == 5 and jobs_for(entry, "lint") == 1
    # 4 shards + 1 collect = 5 > 4: never fits
    decision = go(t, trust=FakeTrust(("gh", "unit", "submit")))
    assert decision.backend.name == "loc"
    t = table(gh(max_parallel=6, shards={"unit": 4}), local())
    decision = go(t, trust=FakeTrust(("gh", "unit", "submit")))
    assert decision.backend.name == "gh" and decision.shards == 4
    assert decision.jobs("unit") == 5
    charged = Observation().charged("gh", decision.jobs("unit"))
    assert go(t, trust=FakeTrust(("gh", "unit", "submit")), obs=charged).backend.name == "loc"


def test_local_max_queued():
    t = table(local("a", max_queued=2), local("b"))
    assert go(t, obs=Observation(in_flight={"a": 1})).backend.name == "a"
    assert go(t, obs=Observation(in_flight={"a": 2})).backend.name == "b"


def test_unshardable_key_is_not_placed_on_a_sharding_remote():
    t = table(gh(shards={"unit": 2}), local())
    trust = FakeTrust(("gh", "unit", "submit"))
    assert go(t, job(shardable=False), trust=trust).backend.name == "loc"
    assert go(t, job(shardable=True), trust=trust).backend.name == "gh"


def test_no_route_is_loud_and_lists_every_entry():
    t = table(
        local("a", enabled=True, accepts={"keys": ["lint"]}), gh("g", accepts={"keys": ["x"]})
    )
    decision = go(t)
    assert isinstance(decision, NoRoute)
    assert [s.name for s in decision.skipped] == ["a", "g"]
    assert "a:" in decision.explain() and "g:" in decision.explain()


def test_route_is_pure_and_reads_no_global_state():
    t = table(gh(), local())
    obs = Observation()
    first = go(t, trust=FakeTrust(), obs=obs)
    second = go(t, trust=FakeTrust(), obs=obs)
    assert first == second
    assert obs == Observation()  # the snapshot is never mutated


# --- shadow placement (D4) ----------------------------------------------------------------


def test_shadow_is_the_first_healthy_remote_trust_stopped():
    t = table(gh("g1"), gh("g2", repository="o/s"), local())
    decision = go(t)
    assert decision.backend.name == "loc"
    assert decision.shadow.name == "g1"  # exactly one, the first


def test_shadow_skips_an_unhealthy_or_full_first_remote():
    t = table(gh("g1"), gh("g2", repository="o/s"), local())
    assert go(t, obs=Observation(unhealthy={"g1": "down"})).shadow.name == "g2"
    assert go(t, obs=Observation(in_flight={"g1": 20})).shadow.name == "g2"


def test_shadow_not_set_when_advisory_shadow_off_or_no_remote_stopped():
    assert go(table(gh(), local(), advisory_shadow=False)).shadow is None
    assert go(table(local())).shadow is None


def test_shadow_not_a_local_entry():
    assert go(table(local("a"), local("b"))).shadow is None


def test_exactly_one_shadow_per_gate_key_and_none_when_a_remote_counts():
    t = table(gh("g1"), gh("g2", repository="o/s"), local())
    decision = go(t, trust=FakeTrust(("g1", "unit", "submit")))
    assert decision.backend.name == "g1" and decision.shadow is None
    # first stopped, a later remote counts: shadow is the earlier stopped one
    decision = go(t, trust=FakeTrust(("g2", "unit", "submit")))
    assert decision.backend.name == "g2" and decision.shadow.name == "g1"


def test_a_shadow_job_targets_only_remotes_and_never_asks_trust():
    t = table(local("a"), gh("g1"), gh("g2", repository="o/s"))
    trust = FakeTrust()
    decision = go(t, job(purpose="shadow"), trust=trust)
    assert decision.backend.name == "g1" and decision.shadow is None
    assert trust.asked == []
    assert decision.skipped[0].name == "a"
    assert go(table(local()), job(purpose="shadow")).__class__ is NoRoute


def test_a_shadow_job_honours_excluded_and_accepts():
    t = table(gh("g1"), gh("g2", repository="o/s"))
    assert go(t, job(purpose="shadow", excluded=frozenset({"g1"}))).backend.name == "g2"


# --- the static check (D4, D6) and the reachable-column table -------------------------------

REACHABLE = {
    "check": ("submit", "finish"),
    "review": ("submit", "finish"),
    "submit": ("submit", "finish"),
    "merge": ("merge", "finish"),
    "molecule": ("molecule", "finish", "finish-exact"),
    "union": ("union", "finish"),
    "postland": ("postland", "finish"),
    "push-main": ("finish",),
    "release": ("finish", "release-exact"),
}


@pytest.mark.parametrize(("phase", "columns"), sorted(REACHABLE.items()))
def test_reachable_column_table(phase, columns):
    assert reachable_columns(phase) == columns
    assert reachable_columns(phase, "refs/heads/main") == columns


def test_unknown_phase_reaches_only_finish():
    assert reachable_columns("nonsense") == ("finish",)


def test_static_problems_off_routing_has_nothing_to_check():
    t = ValidationRoutingConfig.model_validate({"enabled": False, "backends": []})
    assert static_problems(t, AdvisoryOnly(), {"merge": ["unit"]}) == []


def test_static_problems_clean_with_a_local_catch_all():
    t = table(gh(), local())
    assert static_problems(t, AdvisoryOnly(), {p: ["unit"] for p in REACHABLE}) == []


def test_static_problems_key_with_no_local_entry():
    t = table(local(accepts={"keys": ["lint"]}))
    problems = static_problems(t, AdvisoryOnly(), {"check": ["unit", "lint"], "merge": ["unit"]})
    assert any("'unit'" in p and "column finish" in p for p in problems)
    assert any("'unit'" in p and "column submit" in p for p in problems)
    assert any("'unit'" in p and "column merge" in p for p in problems)
    assert not any("'lint'" in p for p in problems)
    assert all("loc: accepts.keys does not admit the key" in p for p in problems)


def test_static_problems_remote_only_is_an_error_at_finish_even_if_it_counts_elsewhere():
    t = table(gh())
    trust = FakeTrust(*[("gh", "unit", c) for c in COLUMNS if c != "finish"])
    problems = static_problems(t, trust, {"merge": ["unit"]})
    assert len(problems) == 1 and "column finish" in problems[0]
    assert "verdicts are advisory at finish" in problems[0]


def test_static_problems_remote_counting_at_every_column_is_fine():
    t = table(gh())
    assert static_problems(t, AcceptsAll(), {"merge": ["unit"]}) == []


def test_static_problems_disabled_entries_do_not_count():
    t = table(local(enabled=False), gh())
    assert static_problems(t, AdvisoryOnly(), {"check": ["unit"]})


def test_static_problems_shardability():
    t = table(gh(shards={"unit": 4, "lint": 1}), local())
    problems = static_problems(t, AdvisoryOnly(), {"check": ["unit"]}, shardable={"lint"})
    assert len(problems) == 1 and "'unit'" in problems[0] and "not shardable" in problems[0]
    assert static_problems(t, AdvisoryOnly(), {"check": ["unit"]}, shardable={"unit"}) == []


def test_static_problems_unshardable_key_makes_a_shard_only_remote_ineligible():
    t = table(gh(shards={"unit": 2}))
    problems = static_problems(t, AcceptsAll(), {"check": ["unit"]}, shardable=())
    assert any("column submit" in p for p in problems)


def test_is_shardable_needs_exactly_one_pytest_line():
    marker = "scripts/pytest_with_report.py"
    assert is_shardable(["echo a", f"uv run {marker} -n 4"])
    assert not is_shardable(["echo a"])
    assert not is_shardable([f"uv run {marker}", f"uv run {marker} -x"])


# --- shardability from the expanded recipe chain (bh-ep351k) ------------------------------

MARKER = "scripts/pytest_with_report.py"


def dry_runs(recipes: dict[str, str]):
    """A planted ``just --dry-run``: each recipe's listing, RecipeUnavailable for any other."""

    def dry_run(recipe: str) -> str:
        if recipe not in recipes:
            raise RecipeUnavailable(f"no recipe {recipe}")
        return recipes[recipe]

    return dry_run


def test_expand_recipe_recurses_into_bare_just_lines_and_drops_comments():
    listing = dry_runs(
        {
            "attest-k": "# why\njust prep\n\njust run --flag\n",
            "prep": "echo prep\njust deeper\n",
            "deeper": "true\n",
        }
    )
    # ``just run --flag`` is not a bare call: the runner runs it as a command, so does routing.
    assert expand_recipe("attest-k", listing) == ["echo prep", "true", "just run --flag"]


def test_a_recipe_cycle_is_unavailable_not_endless():
    with pytest.raises(RecipeUnavailable):
        expand_recipe("attest-k", dry_runs({"attest-k": "just attest-k\n"}))


def test_shardable_keys_needs_exactly_one_pytest_line_in_the_expanded_chain():
    listing = dry_runs(
        {
            # one line, reached only through a nested recipe: shardable
            "attest-nested": "just guard\njust lane\n",
            "guard": "command -v bd >/dev/null || exit 1\n",
            "lane": f"uv run python {MARKER} -n 4 tests -m integration\n",
            # no pytest line: nothing to split
            "attest-none": "uv run ruff check\n",
            # two pytest lines: appending a shard selection to one would not split the other
            "attest-two": f"uv run python {MARKER} tests/a\njust second\n",
            "second": f"uv run python {MARKER} tests/b\n",
            # a nested recipe that cannot be expanded: fail closed
            "attest-broken": "just missing\n",
        }
    )
    keys = ["nested", "none", "two", "broken", "absent"]
    assert shardable_keys(keys, listing) == {"nested"}


def test_sharded_keys_are_the_enabled_gh_entries_keys_above_one_shard():
    t = table(
        gh(shards={"stateful": 4, "unit": 1}),
        gh("off", enabled=False, shards={"docs": 2}),
        gh("other", shards={"integration": 8}),
        local(),
    )
    assert sharded_keys(t) == {"stateful", "integration"}


def test_a_sharded_key_outside_the_gate_is_judged_by_the_catalog_fact():
    """The 0.49.2 refusal: a gate whose pending keys do not include the sharded keys was told
    they were not shardable.  With the catalog fact, the same gate is admitted, and a key the
    fact says cannot be sharded is still refused even though the gate does not run it."""
    t = table(gh(shards={"stateful": 4, "integration": 8}), local())
    gate = {"submit": ["unit"]}
    refused = static_problems(t, AdvisoryOnly(), gate, shardable={"unit"})
    assert sorted(p.split("key ")[1].split(" ")[0] for p in refused) == [
        "'integration'",
        "'stateful'",
    ]
    facts = {"stateful", "integration"}
    assert static_problems(t, AdvisoryOnly(), gate, shardable=facts) == []
    (problem,) = static_problems(t, AdvisoryOnly(), gate, shardable={"stateful"})
    assert "'integration' has 8 shards but is not shardable" in problem


def test_static_problems_deterministic():
    t = table(local(accepts={"keys": ["lint"]}))
    phases = {"merge": ["b", "a"], "check": ["a"]}
    assert static_problems(t, AdvisoryOnly(), phases) == static_problems(t, AdvisoryOnly(), phases)


# --- shard aggregation (D8): against the real contract via the fake backend -----------------


def request(*keys: KeyRequest) -> RemoteRequest:
    return RemoteRequest(
        tree=TREE, commit=COMMIT, bead="bh-x", requester="dev", keys=keys, max_parallel=4
    )


def fetched(tmp_path, *keys: KeyRequest, **script):
    backend = FakeRemoteBackend(workdir=tmp_path, **script)
    ref = backend.submit(request(*keys))
    backend.complete(ref)
    status = backend.poll(ref)
    return status.run, backend.fetch(ref)


def test_aggregate_all_shards_pass_and_reconcile(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit", 4), KeyRequest("lint"))
    assert aggregate_key(ref, KeyRequest("unit", 4), verdicts).outcome == "pass"
    assert aggregate_key(ref, KeyRequest("lint"), verdicts).outcome == "pass"


def test_aggregate_a_genuine_fail_is_red(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit", 2), failing=frozenset({"unit-2-of-2"}))
    assert aggregate_key(ref, KeyRequest("unit", 2), verdicts).outcome == "red"


def test_aggregate_a_fail_stays_red_even_when_the_set_does_not_reconcile(tmp_path):
    ref, verdicts = fetched(
        tmp_path,
        KeyRequest("unit", 3),
        failing=frozenset({"unit-1-of-3"}),
        dropped=frozenset({"unit"}),
    )
    assert any(v.problems for v in verdicts)
    assert aggregate_key(ref, KeyRequest("unit", 3), verdicts).outcome == "red"


def test_aggregate_missing_shard_is_unknown(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit", 3), missing=frozenset({"unit-2-of-3"}))
    result = aggregate_key(ref, KeyRequest("unit", 3), verdicts)
    assert result.outcome == "unknown"
    assert any("missing shard(s) 2" in r for r in result.reasons)


def test_aggregate_unreconciled_counts_is_unknown(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit", 2), dropped=frozenset({"unit"}))
    result = aggregate_key(ref, KeyRequest("unit", 2), verdicts)
    assert result.outcome == "unknown" and result.reasons


def test_aggregate_missing_collect_is_unknown(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit", 2), missing=frozenset({"unit-of-2"}))
    assert aggregate_key(ref, KeyRequest("unit", 2), verdicts).outcome == "unknown"


def test_aggregate_no_verdicts_is_never_green(tmp_path):
    ref, _ = fetched(tmp_path, KeyRequest("unit"))
    result = aggregate_key(ref, KeyRequest("unit"), [])
    assert result.outcome == "unknown"
    assert "missing shard(s) 1" in result.reasons[0]


def test_aggregate_vacuous_is_unknown_not_red(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit"))
    vacuous = []
    for v in verdicts:
        body = {**v.verdict, "counts": {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}}
        vacuous.append(type(v)(shard=v.shard, verdict=body, junit_paths=v.junit_paths))
    result = aggregate_key(ref, KeyRequest("unit"), vacuous)
    assert result.outcome == "unknown" and "vacuous" in result.reasons[0]


def test_aggregate_identity_refused_verdict_counts_for_nothing(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit"), failing=frozenset({"unit-1-of-1"}))
    other = ref.with_run(ref.run_id + 1, 1)  # a different run than the verdicts name
    result = aggregate_key(other, KeyRequest("unit"), verdicts)
    assert result.outcome == "unknown"  # not red: an unidentified fail is not a genuine one
    assert any("identity refused" in r for r in result.reasons)


def test_aggregate_ignores_other_keys_verdicts(tmp_path):
    ref, verdicts = fetched(
        tmp_path, KeyRequest("unit"), KeyRequest("lint"), failing=frozenset({"lint-1-of-1"})
    )
    assert aggregate_key(ref, KeyRequest("unit"), verdicts).outcome == "pass"
    assert aggregate_key(ref, KeyRequest("lint"), verdicts).outcome == "red"


def test_aggregate_duplicate_shard_is_unknown(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit"))
    result = aggregate_key(ref, KeyRequest("unit"), [*verdicts, *verdicts])
    assert result.outcome == "unknown"
    assert any("fetched twice" in r for r in result.reasons)


def test_aggregate_error_shard_is_unknown(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("unit"))
    body = {**verdicts[0].verdict, "outcome": "error", "exit_code": None}
    errored = [type(verdicts[0])(shard=verdicts[0].shard, verdict=body)]
    assert aggregate_key(ref, KeyRequest("unit"), errored).outcome == "unknown"


# --- non-pytest keys: a declared key skips JUnit counts, never a claimed one (bh-l1igk7) ------


def _no_junit(verdicts, **changes):
    """The verdicts as the validator reports a key that ran no pytest (run 49737597220's rust)."""
    out = []
    for v in verdicts:
        body = {k: val for k, val in v.verdict.items() if k not in ("junit", "counts")}
        body.update({"junit_expected": False, **changes})
        out.append(type(v)(shard=v.shard, verdict=body, junit_paths=()))
    return out


@pytest.mark.parametrize("key", sorted(NON_PYTEST_KEYS))
def test_aggregate_declared_non_pytest_key_passes_without_counts(tmp_path, key):
    ref, verdicts = fetched(tmp_path, KeyRequest(key))
    assert aggregate_key(ref, KeyRequest(key), _no_junit(verdicts)).outcome == "pass"


def test_aggregate_pytest_key_claiming_no_junit_is_refused(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("stateful"))
    result = aggregate_key(ref, KeyRequest("stateful"), _no_junit(verdicts))
    assert result.outcome == "unknown"
    assert any("has no JUnit counts" in r for r in result.reasons)


def test_aggregate_pytest_key_without_counts_still_refused(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("stateful"))
    bare = [
        type(v)(
            shard=v.shard,
            verdict={k: val for k, val in v.verdict.items() if k not in ("junit", "counts")},
            junit_paths=(),
        )
        for v in verdicts
    ]
    assert aggregate_key(ref, KeyRequest("stateful"), bare).outcome == "unknown"


def test_aggregate_non_pytest_key_nonzero_exit_is_red(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("rust"), failing=frozenset({"rust-1-of-1"}))
    result = aggregate_key(ref, KeyRequest("rust"), _no_junit(verdicts))
    assert result.outcome == "red"


def test_aggregate_non_pytest_key_error_outcome_is_unknown(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("rust"))
    errored = _no_junit(verdicts, outcome="error", exit_code=None)
    assert aggregate_key(ref, KeyRequest("rust"), errored).outcome == "unknown"


def test_aggregate_non_pytest_key_missing_verdict_is_unknown(tmp_path):
    ref, _verdicts = fetched(tmp_path, KeyRequest("rust"))
    assert aggregate_key(ref, KeyRequest("rust"), []).outcome == "unknown"


def test_aggregate_non_pytest_key_with_zero_counts_stays_vacuous(tmp_path):
    ref, verdicts = fetched(tmp_path, KeyRequest("docs"))
    zero = []
    for v in verdicts:
        body = {**v.verdict, "counts": {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}}
        zero.append(type(v)(shard=v.shard, verdict=body, junit_paths=v.junit_paths))
    assert aggregate_key(ref, KeyRequest("docs"), zero).outcome == "unknown"


# --- literal real verdicts (runs 49737597220 rust, 49759545432 docs/unit/architecture-contracts) --

REAL_VERDICTS = Path(__file__).parent / "fixtures" / "non_pytest_verdicts"
REAL_KEYS = ("docs", "rust", "unit", "architecture-contracts")


def _real(key: str, **changes) -> tuple[RunRef, RemoteVerdict]:
    body = {**json.loads((REAL_VERDICTS / f"{key}.json").read_text()), **changes}
    run_id = int(body["run_url"].rsplit("/", 1)[1])
    ref = RunRef(
        backend="gh-actions",
        repository="beadhive/beadhive",
        ref="refs/heads/validate/x",
        head_sha="0" * 40,
        commit=body["sha"],
        tree=body["tree"],
        bead=body["bead"],
        run_id=run_id,
        run_attempt=1,
    )
    return ref, RemoteVerdict(shard=parse_artifact_name(f"verdict-{key}-1-of-1"), verdict=body)


def test_the_real_fixtures_are_the_declared_non_pytest_keys():
    assert set(REAL_KEYS) <= NON_PYTEST_KEYS


@pytest.mark.parametrize("key", REAL_KEYS)
def test_real_verdict_passes_aggregate_and_reconcile(key):
    ref, verdict = _real(key)
    assert aggregate_key(ref, KeyRequest(key), [verdict]).outcome == "pass"
    # a one-shard key is never reconciled by the backends; called directly, the only problem is
    # the absent collect document, never the shard's lack of JUnit counts
    problems = reconcile_shards(ref, KeyRequest(key), None, [verdict])
    assert len(problems) == 1 and "no collect document" in problems[0]


@pytest.mark.parametrize("key", REAL_KEYS)
def test_real_verdict_passes_the_shard_verdicts_check(key):
    ref, verdict = _real(key)
    result = RemoteResult(ref=ref, verdicts=(verdict,))
    check = _shard_verdicts_check({"shards": {"count": 1}}, key, result)
    assert check.ok, check


@pytest.mark.parametrize("key", REAL_KEYS)
def test_real_verdict_with_a_failing_outcome_is_red(key):
    ref, verdict = _real(key, outcome="fail", exit_code=1)
    assert aggregate_key(ref, KeyRequest(key), [verdict]).outcome == "red"


def test_real_verdict_relabelled_as_a_pytest_key_is_refused():
    ref, verdict = _real("docs")
    for key in ("stateful", "packages", "integration"):
        body = {**verdict.verdict, "key": key}
        shard = parse_artifact_name(f"verdict-{key}-1-of-1")
        got = aggregate_key(ref, KeyRequest(key), [RemoteVerdict(shard=shard, verdict=body)])
        assert got.outcome == "unknown", key
        assert any("no JUnit counts" in r for r in got.reasons)


def test_counts_problem_judges_the_request_key_not_the_body_key():
    _ref_, verdict = _real("docs")
    parsed = parse_advisory_verdict(dict(verdict.verdict))
    assert counts_problem(parsed, "docs") is None
    assert counts_problem(parsed, "stateful") == "has no JUnit counts"
    # a body claiming a non-pytest key while judged as another one is never trusted
    assert counts_problem({**parsed, "key": "stateful"}, "docs") == "has no JUnit counts"


@pytest.mark.reads_repo(paths=["**"])
def test_non_pytest_keys_match_the_validators_expansion():
    """Drift guard: a key is declared non-pytest exactly when its recipe expands to no pytest."""
    if shutil.which("just") is None:
        pytest.skip("just is not installed")
    from scripts import validate_runner
    from scripts.check_attest_catalog import KEY_RECIPES

    declared = {
        key
        for key in KEY_RECIPES
        if not validate_runner.pytest_lines(
            validate_runner.expand(f"attest-{key}", validate_runner.just_dry_run)
        )
    }
    assert declared == set(NON_PYTEST_KEYS)
