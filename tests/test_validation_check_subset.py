"""The check-phase subset of a key routed remotely at submit (bh-xx29pj).

Acceptance rows: a rust change checked while rust routes remotely runs the subset and shows the
selection; rust routed local only runs the full key at check; a red outside the subset fails at
submit, where the full key runs remotely, before merge; the subset disabled in config runs the
full key at check.  Every collaborator is a fake: no git, no just, no network, no clock.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from beadhive import selective_validation
from beadhive.modules.config.contracts import AttestConfig, GateConfig
from beadhive.modules.work.application import check_subset, stateful_probe
from beadhive.modules.work.domain.impact import AttestKey, ImpactReceipt, KeyEvidence

RUST = AttestKey(name="rust", cmd="just attest-rust")
UNIT = AttestKey(name="unit", cmd="just attest-unit")
JUSTFILE = "attest-rust:\n    just rust-test\n\ncheck-subset-rust base:\n    echo {{base}}\n"
_REMOTE = {
    "name": "gh-actions",
    "type": "gh-actions",
    "repository": "example/repo",
    "dispatch": "main-with-input",
    "accepts": {"keys": ["rust"]},
}
_LOCAL = {"name": "factory-local", "type": "local"}


@pytest.fixture(autouse=True)
def _no_stateful_probe(monkeypatch):
    """These gates validate a made-up repo or commit, where git cannot read the stateful probe's
    manifest: a red probe since bh-v8umvw, not the silent skip it was. The probe has its own
    tests (tests/test_stateful_probe.py); here it is planned away."""
    monkeypatch.setattr(
        selective_validation,
        "_stateful_probe_plan",
        lambda *_a, **_k: stateful_probe.Plan(key=None),
    )


def _cfg(*, enabled=None, submit=None, model="keys", backends=(_REMOTE, _LOCAL), routing=True):
    gate: dict = {"model": model, "profiles": {"check": ["unit", "rust"]}}
    if submit is not None:
        gate["profiles"]["submit"] = submit
    if enabled is not None:
        gate["check_subset"] = {"enabled": enabled}
    work: dict = {"gate": gate}
    if routing:
        work["validation_routing"] = {"enabled": True, "backends": list(backends)}
    return {"work": work}


def _remote(key):
    return ("gh-actions", "") if key == "rust" else (None, f"{key} is routed local only")


@pytest.fixture
def decide(monkeypatch):
    """``decide(cfg, ...)``: the gate's real settings resolution and decision for (rust, unit),
    with the candidate's justfile and the remote lookup faked."""

    def run(cfg, *, entry=None, phase="check", recipe=True, remote=_remote, justfile=JUSTFILE):
        monkeypatch.setattr(
            selective_validation, "_justfile_at", lambda *_a: justfile if recipe else ""
        )
        monkeypatch.setattr(selective_validation, "_remote_entry_for", lambda *_a: remote)
        return selective_validation._check_subset(
            entry or {}, cfg, phase, [RUST, UNIT], "/repo", "base0", "head"
        )

    return run


# ---- the decision ---------------------------------------------------------------------------


def test_a_remotely_routed_key_with_a_recipe_runs_its_subset_at_check(decide) -> None:
    decisions = decide(_cfg())

    assert set(decisions) == {"rust"}  # unit has no subset recipe: untouched, no line
    assert decisions["rust"].cmd == "just check-subset-rust base0"
    assert "routes to gh-actions at submit" in decisions["rust"].reason


@pytest.mark.parametrize("phase", ["submit", "review", "merge", "molecule", None])
def test_every_other_phase_is_unchanged(decide, phase) -> None:
    assert decide(_cfg(), phase=phase) == {}


def test_a_hive_without_the_recipe_sees_nothing_new(decide, capsys) -> None:
    assert decide(_cfg(), recipe=False) == {}
    assert decide(_cfg(), justfile="attest-rust:\n    true\n") == {}
    assert capsys.readouterr().out == ""


def test_routed_local_only_runs_the_full_key_and_says_why(decide) -> None:
    decisions = decide(_cfg(), remote=lambda key: (None, f"{key} is routed local only"))

    assert decisions["rust"].cmd is None
    assert decisions["rust"].reason == "rust is routed local only"


def test_disabled_in_config_runs_the_full_key_at_check(decide) -> None:
    decisions = decide(_cfg(enabled=False))

    assert decisions["rust"].cmd is None
    assert decisions["rust"].reason == "work.gate.check_subset.enabled is false"


def test_the_hive_layer_beats_the_global_switch(decide) -> None:
    on = {"work": {"gate": {"check_subset": {"enabled": True}}}}
    off = {"work": {"gate": {"check_subset": {"enabled": False}}}}

    assert decide(_cfg(enabled=False), entry=on)["rust"].subset
    assert not decide(_cfg(), entry=off)["rust"].subset


def test_a_submit_profile_without_the_key_runs_it_in_full_here(decide) -> None:
    decisions = decide(_cfg(submit=["unit"]))

    assert decisions["rust"].cmd is None
    assert "submit profile does not require rust" in decisions["rust"].reason


def test_a_submit_profile_naming_the_key_keeps_the_subset(decide) -> None:
    assert decide(_cfg(submit=["unit", "rust"]))["rust"].subset


def test_the_legacy_model_runs_the_full_key(decide) -> None:
    decisions = decide(_cfg(model="legacy"))
    assert decisions["rust"].reason == "routing applies to work.gate.model: keys only"


def test_the_schema_defaults_are_on_with_the_documented_prefix() -> None:
    gate = GateConfig.model_validate({})
    assert gate.check_subset.enabled is True
    assert gate.check_subset.recipe_prefix == "check-subset-"
    assert check_subset.Settings().enabled is True
    with pytest.raises(ValueError):
        GateConfig.model_validate({"check_subset": {"recipe_prefix": "bad prefix"}})
    with pytest.raises(ValueError):
        GateConfig.model_validate({"check_subset": {"surprise": 1}})


def test_a_configured_prefix_names_the_recipe(decide) -> None:
    cfg = _cfg()
    cfg["work"]["gate"]["check_subset"] = {"recipe_prefix": "quick-"}

    decisions = decide(cfg, justfile="quick-rust base:\n    true\n")
    assert decisions["rust"].cmd == "just quick-rust base0"
    assert check_subset.recipe_prefix("bad prefix") == "check-subset-"


def test_no_measuring_base_runs_the_full_key() -> None:
    decisions = check_subset.plan(
        check_subset.Settings(),
        phase="check",
        keys=[RUST],
        base_rev="",
        has_recipe=lambda _name: True,
        remote_for=_remote,
    )
    assert decisions["rust"].cmd is None


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("check-subset-rust base:\n", True),
        ("check-subset-rust:\n", True),
        ("@check-subset-rust base:\n", True),
        ("check-subset-rust := 'x'\n", False),
        ("check-subset-rusty base:\n", False),
        ("  check-subset-rust base:\n", False),
        ("", False),
    ],
)
def test_justfile_defines_reads_recipe_headers_only(text, found) -> None:
    assert check_subset.justfile_defines(text, "check-subset-rust") is found


# ---- the remote lookup ----------------------------------------------------------------------


@pytest.fixture
def no_host_layer(monkeypatch):
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)


def test_remote_lookup_names_the_admitting_remote_entry(no_host_layer) -> None:
    remote_for = selective_validation._remote_entry_for(_cfg(), {}, [RUST, UNIT])

    assert remote_for("rust") == ("gh-actions", "")
    unit, why = remote_for("unit")
    assert unit is None
    assert why == (
        "unit is routed local only (local entry 'factory-local' takes it first at submit; "
        "passed over gh-actions: accepts.keys does not admit the key)"
    )


def test_remote_lookup_with_only_a_local_entry_is_local_only(no_host_layer) -> None:
    remote_for = selective_validation._remote_entry_for(_cfg(backends=(_LOCAL,)), {})
    assert remote_for("rust")[0] is None


def test_remote_lookup_follows_the_entry_order_as_submit_routes(no_host_layer) -> None:
    """A local entry listed before the remote takes the key at submit: check runs it in full."""
    remote_for = selective_validation._remote_entry_for(_cfg(backends=(_LOCAL, _REMOTE)), {})

    assert remote_for("rust") == (
        None,
        "rust is routed local only (local entry 'factory-local' takes it first at submit)",
    )


def test_remote_lookup_with_no_entry_taking_the_key_is_local_only(no_host_layer) -> None:
    remote_for = selective_validation._remote_entry_for(_cfg(backends=(_REMOTE,)), {})

    assert remote_for("unit") == (
        None,
        "unit is routed local only (no enabled routing entry takes it; passed over "
        "gh-actions: accepts.keys does not admit the key)",
    )


_SHORT_REMOTE = {**_REMOTE, "accepts": {"keys": ["rust"], "max_expected_s": 60}}


@pytest.mark.parametrize(
    ("declared", "placed", "reason"),
    [
        # Within the remote's limit: it takes the key, as the router's duration skip would.
        ({"rust": 30.0}, "gh-actions", ""),
        # Longer than the limit: the router passes over the remote, so check runs it in full.
        (
            {"rust": 300.0},
            None,
            "rust is routed local only (local entry 'factory-local' takes it first at submit; "
            "passed over gh-actions: expected wall 300s exceeds max_expected_s 60s)",
        ),
        # No expected wall and unknown_duration: skip (the default): passed over too.
        (
            {},
            None,
            "rust is routed local only (local entry 'factory-local' takes it first at submit; "
            "passed over gh-actions: expected duration unknown (unknown_duration: skip))",
        ),
    ],
)
def test_remote_lookup_respects_max_expected_s(
    monkeypatch, no_host_layer, declared, placed, reason
) -> None:
    from beadhive.modules.work.application.validation_routing import Durations

    seen = []

    def durations(_entry, _cfg, keys):
        seen.append([key.name for key in keys])
        return Durations(declared=declared)

    monkeypatch.setattr(selective_validation, "_route_durations", durations)
    cfg = _cfg(backends=(_SHORT_REMOTE, _LOCAL))
    remote_for = selective_validation._remote_entry_for(cfg, {}, [RUST])

    assert remote_for("rust") == (placed, reason)
    assert seen == [["rust"]]


def test_remote_lookup_with_routing_off_is_local_only() -> None:
    remote_for = selective_validation._remote_entry_for(_cfg(routing=False), {})
    assert remote_for("rust") == (None, "rust is routed local only (validation routing is off)")


def test_a_host_that_turns_routing_off_makes_every_key_local(monkeypatch) -> None:
    monkeypatch.setattr(
        selective_validation, "_host_work", lambda: {"validation_routing": {"enabled": False}}
    )
    remote_for = selective_validation._remote_entry_for(_cfg(), {})
    assert remote_for("rust")[0] is None


# ---- through the gate -----------------------------------------------------------------------


class _Resolver:
    def resolve(self, _repo, _base, _head, keys):
        return ImpactReceipt(
            backend="paths",
            backend_version="1",
            base_tree="base",
            head_tree="head",
            changed_paths=("crates/beadhive/src/native/ops/work_read.rs",),
            unowned_paths=(),
            global_inputs_hit=(),
            invalidated_keys=tuple(key.name for key in keys),
            unaffected_keys=(),
            evidence={key.name: KeyEvidence("paths") for key in keys},
        )


class _Ledger:
    """Verdicts by (tree, command), as the real ledger keys them."""

    def __init__(self) -> None:
        self.greens: set[str] = set()

    def key_verdict(self, _entry, rev, key, cfg=None):  # noqa: ARG002
        ledger = selective_validation.validation_ledger
        state = (
            ledger.KeyVerdictState.CURRENT
            if key.cmd in self.greens
            else ledger.KeyVerdictState.ABSENT
        )
        record = {"exit_code": 0} if key.cmd in self.greens else None
        return ledger.KeyVerdict(key.name, rev, "hash", state, record)


class _Gate:
    """A routed gate whose remote keys answer ``results``."""

    def __init__(self, keys, results):
        self.keys = keys
        self.results = {key.name: results[key.name] for key in keys if key.name in results}
        self.local = [key.name for key in keys if key.name not in results]

    def finish(self, _run_local, stopped, on_red=None):  # noqa: ARG002
        return {}

    def retry_local(self, _name, rc, _rerun):
        return rc

    def close(self):
        pass


def _gate(monkeypatch, cfg, phase, *, ledger, remote_results=None, routed_seen=None):
    ran: list[str] = []
    attest = AttestConfig.model_validate(
        {"keys": [{"name": "unit", "cmd": "just attest-unit"}, {"name": "rust", "cmd": RUST.cmd}]}
    )
    monkeypatch.setattr(selective_validation.config, "attest_config", lambda *_: attest)
    monkeypatch.setattr(selective_validation, "impact_resolver", lambda *_a, **_k: _Resolver())
    monkeypatch.setattr(selective_validation, "catalog_ok", lambda *_a, **_k: True)
    monkeypatch.setattr(selective_validation, "historical_costs", lambda *_a: {})
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)
    monkeypatch.setattr(selective_validation, "_justfile_at", lambda *_a: JUSTFILE)
    monkeypatch.setattr(selective_validation.validation_ledger, "key_verdict", ledger.key_verdict)
    monkeypatch.setattr(
        selective_validation.validation_ledger,
        "is_qualifying_green",
        lambda record: (record or {}).get("exit_code") == 0,
    )
    monkeypatch.setattr(
        selective_validation.validation_ledger, "carry_key_verdict", lambda *_a, **_k: False
    )
    monkeypatch.setattr(selective_validation, "_attested_reuse", lambda *_a, **_k: None)

    def router(_entry, _cfg, *, pending, **_k):
        if routed_seen is not None:
            routed_seen.append([key.name for key in pending])
        return SimpleNamespace() if remote_results is not None else None

    monkeypatch.setattr(selective_validation, "_gate_router", router)
    monkeypatch.setattr(
        selective_validation,
        "_start_gate",
        lambda _router, _entry, _repo, _head, _bead, _runner, keys, *_a: _Gate(
            keys, remote_results or {}
        ),
    )

    def runner(cmd):
        ran.append(cmd)
        ledger.greens.add(cmd)
        return 0

    rc = selective_validation.run(
        {},
        cfg,
        base_rev="base0",
        head_rev="head",
        repo_path="/repo",
        runner=runner,
        phase=phase,
    )
    return rc, ran


def test_check_runs_the_rust_subset_locally_unrouted_and_shows_why(monkeypatch, capsys) -> None:
    routed: list[list[str]] = []
    rc, ran = _gate(monkeypatch, _cfg(), "check", ledger=_Ledger(), routed_seen=routed)

    assert rc == 0
    assert sorted(ran) == ["just attest-unit", "just check-subset-rust base0"]
    assert routed == [["unit"]]  # the subset is never handed to the router
    out = capsys.readouterr().out
    assert (
        "rust: check subset `just check-subset-rust base0` instead of `just attest-rust` "
        "(rust routes to gh-actions at submit" in out
    )


def test_check_with_rust_routed_local_only_runs_the_full_key(monkeypatch, capsys) -> None:
    rc, ran = _gate(monkeypatch, _cfg(backends=(_LOCAL,)), "check", ledger=_Ledger())

    assert rc == 0
    assert sorted(ran) == ["just attest-rust", "just attest-unit"]
    assert "rust: full key at check (rust is routed local only" in capsys.readouterr().out


def test_check_with_the_subset_disabled_runs_the_full_key(monkeypatch, capsys) -> None:
    rc, ran = _gate(monkeypatch, _cfg(enabled=False), "check", ledger=_Ledger())

    assert rc == 0
    assert sorted(ran) == ["just attest-rust", "just attest-unit"]
    assert "rust: full key at check (work.gate.check_subset.enabled is false)" in (
        capsys.readouterr().out
    )


def test_a_red_outside_the_subset_fails_at_submit_where_the_full_key_runs_remotely(
    monkeypatch, capsys
) -> None:
    ledger = _Ledger()
    rc, ran = _gate(monkeypatch, _cfg(), "check", ledger=ledger)
    assert rc == 0 and "just check-subset-rust base0" in ran
    capsys.readouterr()

    # Submit: the subset's green is under its own command, so the full key is not reused; it is
    # routed to the remote, whose run of a replay case the subset left out is red.
    routed: list[list[str]] = []
    rc, ran = _gate(
        monkeypatch, _cfg(), "submit", ledger=ledger, remote_results={"rust": 1}, routed_seen=routed
    )

    assert rc == 1
    assert routed == [["rust"]]  # unit is reused from check's exact-tree green
    assert ran == []
    assert "check subset" not in capsys.readouterr().out


# ---- packages, bd-cli, hq-storage (bh-c0291r) ------------------------------------------------

_PKG_KEYS = ("packages", "bd-cli", "hq-storage")


@pytest.mark.reads_repo(paths=["justfile"])
def test_the_real_justfile_defines_a_subset_recipe_per_package_key() -> None:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "justfile").read_text(encoding="utf-8")
    for key in _PKG_KEYS:
        assert check_subset.justfile_defines(text, f"check-subset-{key}")
        recipe = text.split(f"\ncheck-subset-{key} base:\n", 1)[1].split("\n\n", 1)[0]
        assert "uv build" not in recipe  # the wheel builds are the full key's
        assert "pytest_with_report.py" in recipe


def test_each_package_key_routed_remotely_plans_its_subset_and_local_stays_full() -> None:
    keys = [AttestKey(name=k, cmd=f"just attest-{k}") for k in _PKG_KEYS]
    justfile = "".join(f"check-subset-{k} base:\n    true\n\n" for k in _PKG_KEYS)

    def run(remote):
        return check_subset.plan(
            check_subset.Settings(),
            phase="check",
            keys=keys,
            base_rev="base0",
            has_recipe=lambda n: check_subset.justfile_defines(justfile, n),
            remote_for=remote,
        )

    routed = run(lambda _k: ("gh-actions", ""))
    assert {k: d.cmd for k, d in routed.items()} == {
        k: f"just check-subset-{k} base0" for k in _PKG_KEYS
    }
    local = run(lambda k: (None, f"{k} is routed local only"))
    assert all(d.cmd is None for d in local.values())
    assert run(lambda _k: ("gh-actions", ""))["bd-cli"].subset
