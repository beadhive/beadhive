"""The ``release-exact`` dispatch and read in ``selective_validation`` (bh-9booql; trust ADR
Amendment RX, RX.3 and RX.5).

The remote half of ``just remote-attest`` (:func:`selective_validation.dispatch_release`), the
predicate's opt-in ``release-exact`` source (``attested_green(..., release_commit=R)``), the
config-only predicates, the shadow ingest of a ``release-exact`` entry, and the caller invariant
(the preflight is the only reader that passes R).  Against the in-memory fake backend, a real
route ledger and a throwaway git hive; no network, no wall-clock wait, planted dummy values only.

| Check | Expected | Tests |
|---|---|---|
| Every release key accepted remotely | each satisfied by its re-verified attestation |
  ``test_every_key_absent_locally_stands_on_its_release_exact_attestation`` |
| One key red locally, unaccepted or not re-verifying | the predicate refuses and names it |
  ``test_a_local_current_red_*``, ``test_a_key_whose_attestation_does_not_reverify_*`` |
| Remote result in the local ledger | none written |
  ``test_dispatch_release_*_writes_no_local_record`` |
| release-exact not configured | today's predicate, nothing read |
  ``test_without_a_release_commit_*``, ``test_the_predicates_*_unconfigured`` |
| Only the preflight passes a candidate | AST over the source tree |
  ``test_only_the_preflight_passes_a_release_commit_to_the_predicate`` |
| Shadow ingest of a release-exact entry | ledger facts kept, purpose ``shadow`` |
  ``test_the_shadow_ingest_of_a_release_exact_entry_keeps_its_ledger_facts`` |
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from tests.test_validation_routed_gate import (
    REPOSITORY,
    DispatchFake,
    Trust,
    _cfg,
    _sh,
    fleet,
    gh,
    git_env,
    hive,
    local,
)

from beadhive.modules.work.domain.landing_boundary import release_label
from beadhive.modules.work.domain.remote_attestation import command_hash

# The fixtures this module reuses by name.
_FIXTURES = (fleet, git_env, hive)

EXACT = "release-exact"
ROOT = Path(__file__).resolve().parents[1]


def _head(repo: Path) -> str:
    return _sh(repo, "rev-parse", "HEAD^{commit}")


def _tree(repo: Path) -> str:
    return _sh(repo, "rev-parse", "HEAD^{tree}")


def _routing() -> dict:
    return {"enabled": True, "backends": [gh("gh-m", dispatch="main-with-input"), local()]}


class ReleaseTrust(Trust):
    """Counts ``unit`` on ``gh-m`` at ``release-exact`` only (as ``accept_keys: [unit]``);
    records every ``attest`` and every shadow evaluation."""

    def __init__(self, *remote: str, keys=("unit",), **kw) -> None:
        super().__init__(*remote, **kw)
        self.keys = set(keys)
        self.evaluated: list[tuple] = []

    def counts(self, entry, key, boundary) -> bool:
        return entry.type == "local" or (
            entry.name in self.remote and key in self.keys and boundary == EXACT
        )

    def shadow_evaluate(self, entry, key, boundary, tree, cmd_hash, result, *, purpose):
        self.evaluated.append((entry.name, key, boundary, purpose, result.ledger))
        return f"report:{key}"


def _install(monkeypatch, trust):
    from beadhive.bootstrap import validation_routing as routing

    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: trust)
    reports: list = []
    monkeypatch.setattr(
        routing.AttestedStore, "write_report", lambda _s, report: reports.append(report)
    )
    return reports


def _ledger(repo: Path):
    from beadhive import private_paths
    from beadhive.modules.work.application.route_ledger import RouteLedger

    return RouteLedger(private_paths.git_private_root(repo) / "validation" / "routes")


def _assert_no_local_record(repo: Path, *names: str) -> None:
    from beadhive import private_paths

    validation = private_paths.git_private_root(repo) / "validation"
    tree = _tree(repo)
    for name in names:
        digest = command_hash(f"just attest-{name}")
        assert not (validation / "verdicts" / tree / f"{digest}.json").exists()
        assert not (validation / "carried" / tree / f"{digest}.json").exists()
        assert not any(
            f"just attest-{name}".encode() in path.read_bytes()
            for path in (validation / "runs").rglob("*")
            if path.is_file()
        )


# ---- dispatch_release: the remote half of `just remote-attest` (RX.3 steps 1-2) ---------------


def test_dispatch_release_sends_every_release_key_for_r_and_writes_no_local_record(
    hive, fleet, monkeypatch, capsys
):
    from beadhive import selective_validation

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    trust = ReleaseTrust("gh-m")
    reports = _install(monkeypatch, trust)
    head = _head(repo)
    found = selective_validation.dispatch_release(entry, _cfg(_routing()), commit=head)
    assert found.refused == "" and found.accepted == frozenset({"unit"})
    assert found.keys == ("unit", "docs") and len(found.sent) == 1
    # one gate request for R, named for R's release label, carrying docs as evidence
    (run,) = fleet.fakes["gh-m"]._runs.values()
    assert run.request.commit == head and run.request.bead == release_label(head)
    assert sorted(k.key for k in run.request.keys) == ["docs", "unit"]
    assert [p for p, _ref in fleet.fakes["gh-m"].purposes] == ["gate"]
    assert [a[1:3] for a in trust.attested] == [("unit", EXACT)]  # attest at release-exact
    assert [(e[1], e[2], e[3]) for e in trust.evaluated] == [("docs", EXACT, "gate")]
    assert trust.evaluated[0][4].boundary == EXACT and reports == ["report:docs"]
    assert "accepted at release-exact; not recorded in the local ledger" in capsys.readouterr().out
    _assert_no_local_record(repo, "unit", "docs")


def test_dispatch_release_in_shadow_opens_a_release_exact_shadow_and_runs_nothing(
    hive, fleet, monkeypatch
):
    from beadhive import selective_validation

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    _install(monkeypatch, ReleaseTrust("gh-m", keys=()))  # nothing counts: shadow_at
    head = _head(repo)
    found = selective_validation.dispatch_release(entry, _cfg(_routing()), commit=head)
    assert found.refused == "" and found.accepted == frozenset() and len(found.sent) == 1
    (shadow,) = _ledger(repo).entries()
    assert (shadow.purpose, shadow.boundary) == ("shadow", EXACT)
    assert shadow.ref.bead == release_label(head) and sorted(shadow.keys) == ["docs", "unit"]
    assert shadow.facts.bead == release_label(head) and shadow.facts.candidate is None
    assert [p for p, _ref in fleet.fakes["gh-m"].purposes] == ["shadow"]
    _assert_no_local_record(repo, "unit", "docs")


def test_dispatch_release_a_remote_answer_that_is_not_accepted_runs_nothing_here(
    hive, fleet, monkeypatch, capsys
):
    from beadhive import selective_validation

    entry, repo = hive
    fleet.classes["gh-m"] = DispatchFake
    _install(monkeypatch, ReleaseTrust("gh-m", decision="advisory"))
    found = selective_validation.dispatch_release(entry, _cfg(_routing()), commit=_head(repo))
    assert found.accepted == frozenset() and found.refused == ""
    assert "unit: not accepted remotely; it needs local evidence" in capsys.readouterr().out
    _assert_no_local_record(repo, "unit", "docs")


def test_dispatch_release_refuses_with_routing_off(hive):
    from beadhive import selective_validation

    entry, repo = hive
    found = selective_validation.dispatch_release(entry, _cfg(None), commit=_head(repo))
    assert found.refused and found.sent == () and found.accepted == frozenset()


def test_a_release_gate_whose_head_is_not_r_drops_the_release_commit(hive, fleet, monkeypatch):
    """R1 before any column read: a gate whose head is not R (or whose request is not named for
    R's label) never reaches ``release-exact``."""
    from beadhive import selective_validation

    entry, repo = hive
    seen: list = []
    real = selective_validation._attested_reuse

    def spy(entry, cfg, phase, target_ref, candidate=None, **kw):
        seen.append(kw.get("release_commit"))
        return real(entry, cfg, phase, target_ref, candidate, **kw)

    monkeypatch.setattr(selective_validation, "_attested_reuse", spy)

    def runner(command):
        from beadhive import validation_ledger

        validation_ledger.record(entry, "HEAD", command, 0)
        return 0

    for commit, bead in (("e" * 40, release_label("e" * 40)), (_head(repo), "bh-other")):
        selective_validation.run(
            entry,
            _cfg(None),
            base_rev="HEAD",
            head_rev="HEAD",
            runner=runner,
            full=True,
            phase="release",
            target_ref="main",
            bead=bead,
            release_commit=commit,
            routed=False,
        )
    assert seen == [None, None]


# ---- attested_green with the release-exact source (RX.3 step 3) ------------------------------


class _Hit:
    class entry:  # noqa: N801 -- a planted TrustReport stand-in
        name = "gh-m"
        type = "gh-actions"

    class binding:  # noqa: N801
        run_id = 4242
        repository = REPOSITORY


class _Reuse:
    """A boundary read filter whose lookup answers ``hits[key]`` (or raises)."""

    def __init__(self, hits, boundary=EXACT) -> None:
        self.hits = hits
        self.boundary = boundary
        self.looked: list[tuple] = []

    def lookup(self, key, cmd_hash, tree):
        self.looked.append((key, cmd_hash, tree))
        found = self.hits.get(key)
        if isinstance(found, Exception):
            raise found
        return found


def _green(entry, monkeypatch, reuse, *, release_commit, sources=None):
    from beadhive import selective_validation

    calls: list = []

    def fake(entry, cfg, phase, target_ref, candidate=None, **kw):
        calls.append((phase, target_ref, candidate, kw.get("release_commit")))
        return reuse

    monkeypatch.setattr(selective_validation, "_attested_reuse", fake)
    ok = selective_validation.attested_green(
        entry,
        _cfg(None),
        "HEAD",
        "release",
        **({"release_commit": release_commit} if release_commit else {}),
        **({"sources": sources} if sources is not None else {}),
    )
    return ok, calls


def test_every_key_absent_locally_stands_on_its_release_exact_attestation(hive, monkeypatch):
    entry, repo = hive
    head = _head(repo)
    reuse = _Reuse({"unit": _Hit(), "docs": _Hit()})
    sources: dict = {}
    ok, calls = _green(entry, monkeypatch, reuse, release_commit=head, sources=sources)
    assert ok
    assert calls == [("release", "main", None, head)]  # built once, at R
    assert sorted(key for key, _h, _t in reuse.looked) == ["docs", "unit"]
    assert all(tree == _tree(repo) for _k, _h, tree in reuse.looked)
    assert ("unit", command_hash("just attest-unit"), _tree(repo)) in reuse.looked
    url = f"https://github.com/{REPOSITORY}/actions/runs/4242"
    assert sources["unit"] == (True, f"release-exact attestation (gh-m run 4242 {url})")


def test_without_a_release_commit_the_predicate_is_todays_and_reads_nothing(hive, monkeypatch):
    entry, _repo = hive
    sources: dict = {}
    ok, calls = _green(entry, monkeypatch, _Reuse({}), release_commit=None, sources=sources)
    assert not ok and calls == []
    assert sources == {"docs": (False, "no local verdict"), "unit": (False, "no local verdict")}
    ok, calls = _green(entry, monkeypatch, _Reuse({}), release_commit=None)
    assert not ok and calls == []


def test_a_local_verdict_comes_first_and_only_absent_keys_are_looked_up(hive, monkeypatch):
    from beadhive import validation_ledger

    entry, repo = hive
    validation_ledger.record(entry, "HEAD", "just attest-docs", 0, cfg=_cfg(None))
    reuse = _Reuse({"unit": _Hit(), "docs": _Hit()})
    sources: dict = {}
    ok, _calls = _green(entry, monkeypatch, reuse, release_commit=_head(repo), sources=sources)
    assert ok and [key for key, _h, _t in reuse.looked] == ["unit"]
    assert sources["docs"] == (True, "local current verdict")


def test_a_local_current_red_outvotes_a_remote_green(hive, monkeypatch):
    from beadhive import validation_ledger

    entry, repo = hive
    validation_ledger.record(entry, "HEAD", "just attest-docs", 1, cfg=_cfg(None))
    reuse = _Reuse({"unit": _Hit(), "docs": _Hit()})
    sources: dict = {}
    ok, _calls = _green(entry, monkeypatch, reuse, release_commit=_head(repo), sources=sources)
    assert not ok and "docs" not in [key for key, _h, _t in reuse.looked]
    assert sources["docs"] == (False, "local current verdict is not green")


@pytest.mark.parametrize(
    "hit",
    [None, RuntimeError("planted")],
    ids=["ttl-expired-or-pin-removed", "lookup-raises"],
)
def test_a_key_whose_attestation_does_not_reverify_now_refuses_and_is_named(hive, monkeypatch, hit):
    entry, repo = hive
    sources: dict = {}
    reuse = _Reuse({"unit": hit, "docs": _Hit()})
    ok, _calls = _green(entry, monkeypatch, reuse, release_commit=_head(repo), sources=sources)
    assert not ok
    assert sources["unit"][0] is False and "re-verifies now" in sources["unit"][1]
    assert sources["docs"][0] is True


@pytest.mark.parametrize(
    ("reuse", "why"),
    [(None, "no trust entry accepts release-exact now"), (_Reuse({}, boundary="finish"), "")],
    ids=["column-not-accepted", "a-filter-at-another-column"],
)
def test_a_filter_not_at_release_exact_satisfies_nothing(hive, monkeypatch, reuse, why):
    entry, repo = hive
    sources: dict = {}
    ok, _calls = _green(entry, monkeypatch, reuse, release_commit=_head(repo), sources=sources)
    assert not ok and all(good is False for good, _text in sources.values())
    if reuse is not None:
        assert reuse.looked == []
    assert why in sources["unit"][1]


# ---- the config-only predicates (RX.3 step 1, RX.5) -------------------------------------------


def _rule(**changes) -> dict:
    rule = {
        "type": "gh-actions",
        "mode": "accept",
        "accept_at": ["submit", "merge"],
        "accept_keys": ["unit"],
        "fence_mechanisms": ["sysctl"],
        "validator_digests": ["d" * 64],
        "pins": {
            "repository_id": 123456789,
            "identity": "https://github.com/example/example/.github/workflows/v.yml@refs/heads/main",
            "source_ref": "refs/heads/main",
            "trusted_root_sha256": "e" * 64,
        },
    }
    rule.update(changes)
    return rule


def _trust_cfg(**changes) -> dict:
    return _cfg(_routing(), trust={"gh-m": _rule(**changes)})


def _r5(monkeypatch, **over):
    from beadhive import selective_validation
    from beadhive.bootstrap.attested_validation import HiveTrustSettings

    values = {
        "integration_branch": "main",
        "landing": "local",
        "validation": "relaxed",
        "ttl": __import__("datetime").timedelta(days=1),
        "repo": Path("."),
        "validation_root": None,
        "home": Path("."),
        "shared_land": False,
    }
    values.update(over)
    monkeypatch.setattr(
        selective_validation, "hive_trust_settings", lambda *a, **k: HiveTrustSettings(**values)
    )


@pytest.mark.parametrize(
    ("changes", "configured", "accepted"),
    [
        ({}, False, False),
        ({"shadow_at": [EXACT]}, True, False),
        ({"accept_at": ["submit", EXACT]}, True, True),
        ({"mode": "shadow", "accept_at": ["submit", EXACT]}, True, False),
        ({"mode": "off", "accept_at": ["submit", EXACT]}, False, False),
        ({"accept_at": [EXACT]}, False, False),  # refused config: release-exact without submit
    ],
    ids=["unconfigured", "shadow-at", "accept", "shadow-mode-accept-at", "off", "refused"],
)
def test_the_predicates_read_config_only(hive, monkeypatch, changes, configured, accepted):
    from beadhive import selective_validation

    entry, _repo = hive
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)
    _r5(monkeypatch)
    cfg = _trust_cfg(**changes)
    assert selective_validation.release_exact_configured(cfg, entry) is configured
    assert selective_validation.release_exact_accepted(cfg, entry) is accepted


def test_the_predicates_need_a_main_with_input_entry_and_routing(hive, monkeypatch):
    from beadhive import selective_validation

    entry, _repo = hive
    _r5(monkeypatch)
    plain = _cfg(
        {"enabled": True, "backends": [gh("gh-m"), local()]},
        trust={"gh-m": _rule(accept_at=["submit", EXACT])},
    )
    assert not selective_validation.release_exact_configured(plain, entry)
    assert not selective_validation.release_exact_accepted(plain, entry)
    off = _cfg(None, trust={"gh-m": _rule(accept_at=["submit", EXACT])})
    assert not selective_validation.release_exact_configured(off, entry)
    assert not selective_validation.release_exact_accepted(off, entry)


@pytest.mark.parametrize(
    "over",
    [
        {"validation": "conservative"},
        {"validation": "loose"},
        {"landing": "pr"},
        {"shared_land": True},
        {"shared_land": None},
    ],
    ids=["conservative", "loose", "pr", "shared-land", "shared-land-unknown"],
)
def test_r5_keeps_the_accepting_predicate_false(hive, monkeypatch, over):
    from beadhive import selective_validation

    entry, _repo = hive
    _r5(monkeypatch, **over)
    cfg = _trust_cfg(accept_at=["submit", EXACT])
    assert selective_validation.release_exact_configured(cfg, entry)
    assert not selective_validation.release_exact_accepted(cfg, entry)


def test_the_predicates_read_nothing_past_the_routing_switch_unconfigured(hive, monkeypatch):
    from beadhive import selective_validation
    from beadhive.bootstrap import attested_validation

    entry, _repo = hive

    def boom(*_a, **_k):
        pytest.fail("read past the config while release-exact is configured nowhere")

    monkeypatch.setattr(selective_validation, "hive_trust_settings", boom)
    monkeypatch.setattr(attested_validation, "trust_inputs", boom)
    for cfg in (_cfg(None), _cfg(_routing()), _trust_cfg()):
        assert not selective_validation.release_exact_configured(cfg, entry)
        assert not selective_validation.release_exact_accepted(cfg, entry)


# ---- the shadow ingest of a release-exact entry (review note) --------------------------------


def test_the_shadow_ingest_of_a_release_exact_entry_keeps_its_ledger_facts(tmp_path):
    from beadhive.bootstrap import validation_routing as routing
    from beadhive.modules.work.application.attested_store import AttestedStore
    from beadhive.modules.work.application.route_ledger import RouteLedger
    from beadhive.modules.work.contracts.remote_backend import RunRef
    from beadhive.modules.work.contracts.trust_seam import BackendEntry

    commit, tree = "b" * 40, "a" * 40
    label = release_label(commit)
    ledger = RouteLedger(tmp_path / "routes", now=lambda: 1000.0)
    ref = RunRef("gh-m", REPOSITORY, f"refs/heads/validate/{label}", "c" * 40, commit, tree, label)
    entry = ledger.open(
        ref, type="gh-actions", purpose="shadow", keys=("unit",), jobs=1, boundary=EXACT
    )

    class Policy:
        routed = {"gh-m": BackendEntry("gh-m", "gh-actions", "main-with-input")}
        seen: list = []

        def shadow_evaluate(self, *args, purpose):
            self.seen.append(("shadow_evaluate", args[2], purpose, args[5].ledger))
            return None

        def evaluate(self, *args):
            self.seen.append(("evaluate", args[2], None, args[5].ledger))
            return None

    policy = Policy()
    written = routing._shadow_reports(
        policy,
        AttestedStore(tmp_path / "validation"),
        {"unit": "just attest-unit"},
        {},
        entry,
        [],
        lambda _line: None,
    )
    assert written == 0
    ((how, boundary, purpose, facts),) = policy.seen
    assert (how, boundary, purpose) == ("shadow_evaluate", EXACT, "shadow")
    assert facts is not None and facts.boundary == EXACT and facts.bead == label


# ---- the caller invariant: only the preflight passes R ---------------------------------------


def _calls(tree: ast.AST, name: str):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if called == name:
            yield node


def _enclosing(tree: ast.AST):
    parents: dict = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for child in ast.walk(node):
                parents.setdefault(child, node.name)
    return parents


@pytest.mark.reads_repo(paths=["src/beadhive"])
def test_only_the_preflight_passes_a_release_commit_to_the_predicate():
    """RX.1's caller invariant, structurally: across the package, ``attested_green`` receives
    ``release_commit`` in ``_check_release_exact`` (step 1), which only ``_check_release(...,
    release_exact=True)`` reaches, which only ``preflight`` asks for; and in step 2's two readers
    of B (RX.6, bh-qe5hk5.4), ``await`` and ``_release_push_read``, whose commit comes from step
    2's own switch (``tests/test_release_push_step2.py`` pins that).  ``preview``, the bump-parent
    check and ``prepush`` pass neither."""
    with_r: list[str] = []
    exact_callers: list[str] = []
    for path in sorted((ROOT / "src" / "beadhive").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "attested_green" not in text and "_check_release" not in text:
            continue
        tree = ast.parse(text)
        parents = _enclosing(tree)
        for call in _calls(tree, "attested_green"):
            if any(kw.arg == "release_commit" for kw in call.keywords):
                with_r.append(f"{path.name}:{parents.get(call)}")
        for call in _calls(tree, "_check_release"):
            if any(kw.arg == "release_exact" for kw in call.keywords):
                exact_callers.append(f"{path.name}:{parents.get(call)}")
    assert sorted(with_r) == [
        "release.py:_check_release_exact",
        "release.py:_release_push_read",
        "release.py:await_cmd",
    ]
    assert exact_callers == ["release.py:preflight"]


def test_a_release_label_is_a_valid_request_bead_and_validate_ref():
    """The release label must pass the request contract the phase-2 workflow checks (``is_name``)
    and name a validate ref; whether the hosted workflow takes it end to end is X7's rehearsal."""
    from beadhive.modules.work.domain.remote_validation import is_name, validate_ref_name

    commit = "0123456789abcdef" * 2 + "01234567"
    label = release_label(commit)
    assert label == "release-0123456789ab" and is_name(label)
    assert validate_ref_name(label, commit).endswith(f"/{label}-0123456789ab")
