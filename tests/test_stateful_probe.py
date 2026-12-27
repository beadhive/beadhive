"""The stateful probe at check/submit (bh-k4g7z0): selection, planning and the gate wiring.

Fakes only: the impact resolver, git and the key runner are stubs; no subprocess runs. The two
incident path sets are the real changed-path lists of bh-5ctrpz (a `.lock` literal tripping the
private-path policy) and of bh-jur4jg's container before bh-jur4jg.4 (nine tests the enforcing
data-read guard rejected), selected through this repo's own manifest.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from scripts.root_composition_tests import stateful_only

from beadhive import selective_validation
from beadhive.config_work_settings import gate_stateful_probe
from beadhive.modules.config.contracts import AttestConfig, GateConfig
from beadhive.modules.work.application import check_subset, stateful_probe
from beadhive.modules.work.domain.impact import AttestKey, ImpactReceipt, KeyEvidence

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tests" / "stateful_probe.toml"

_SMALL = """
schema = 1
cmd = "just stateful-probe"
tests = ["tests/test_*.py", "tests/*/test_*.py"]
exclude = ["tests/fixtures/*"]

[[policy]]
name = "repo-policy"
when = ["src/*"]
tests = ["tests/test_policy.py", "tests/test_gone.py"]

[[policy]]
name = "guard"
when = ["tests/harness/guard.py"]
tests = ["tests/test_guard.py"]
"""

_FULL = AttestKey(name="stateful", cmd="just attest-stateful")
_DOCS = AttestKey(name="docs", cmd="just attest-docs")


def _present(*paths):
    present = set(paths)
    return lambda path: path in present


# ---- the manifest ---------------------------------------------------------------------------


def test_manifest_parses_with_defaults() -> None:
    manifest = stateful_probe.parse_manifest(_SMALL)

    assert manifest.cmd == "just stateful-probe"
    assert manifest.key == "stateful"
    assert [group.name for group in manifest.policy] == ["repo-policy", "guard"]


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("schema = [", "not TOML"),
        ('schema = 2\ncmd = "x"', "schema must be 1"),
        ("schema = 1", "cmd must be"),
        ('schema = 1\ncmd = "x"\nsurprise = 1', "unknown field"),
        ('schema = 1\ncmd = "x"\ntests = "tests/*"', "tests must be a list"),
        ('schema = 1\ncmd = "x"\n[[policy]]\nname = "p"\nwhen = []\ntests = ["t"]', "not be empty"),
        ('schema = 1\ncmd = "x"\n[[policy]]\nwhen = ["a"]\ntests = ["t"]', "name must be"),
    ],
)
def test_a_malformed_manifest_is_refused(text, error) -> None:
    with pytest.raises(stateful_probe.ManifestError, match=error):
        stateful_probe.parse_manifest(text)


# ---- selection ------------------------------------------------------------------------------


def test_a_changed_test_module_selects_itself_unless_excluded_or_deleted() -> None:
    manifest = stateful_probe.parse_manifest(_SMALL)
    changed = [
        "tests/test_new.py",
        "tests/unit/modules/work/test_deep.py",
        "tests/fixtures/plugin/test_fixture.py",
        "tests/test_deleted.py",
        "tests/harness/helper.py",
        "docs/WORK.md",
    ]
    present = _present(
        "tests/test_new.py",
        "tests/unit/modules/work/test_deep.py",
        "tests/fixtures/plugin/test_fixture.py",
    )

    selection = stateful_probe.select(manifest, changed, present)

    assert selection.changed_tests == (
        "tests/test_new.py",
        "tests/unit/modules/work/test_deep.py",
    )
    assert selection.groups == ()
    assert selection.tests == selection.changed_tests


def test_a_triggered_policy_group_adds_its_tests_that_exist_at_head() -> None:
    manifest = stateful_probe.parse_manifest(_SMALL)

    selection = stateful_probe.select(
        manifest,
        ["src/beadhive/x.py", "tests/harness/guard.py", "tests/test_policy.py"],
        _present("tests/test_policy.py", "tests/test_guard.py"),
    )

    assert selection.changed_tests == ("tests/test_policy.py",)
    assert selection.groups == (
        ("repo-policy", ("tests/test_policy.py",)),
        ("guard", ("tests/test_guard.py",)),
    )
    assert selection.tests == ("tests/test_guard.py", "tests/test_policy.py")


def test_a_path_unsafe_for_a_shell_word_is_reported_not_run() -> None:
    manifest = stateful_probe.parse_manifest(_SMALL)

    selection = stateful_probe.select(
        manifest, ["tests/test_a b.py"], _present("tests/test_a b.py")
    )

    assert selection.tests == ()
    assert selection.unsafe == ("tests/test_a b.py",)


def test_test_support_modules_are_the_non_test_python_under_a_tests_glob_root() -> None:
    manifest = stateful_probe.parse_manifest(_SMALL)
    changed = [
        "tests/conftest.py",
        "tests/unit/modules/work/conftest.py",
        "tests/harness/helper.py",
        "tests/test_new.py",
        "tests/fixtures/plugin/helper.py",
        "tests/data.toml",
        "src/beadhive/x.py",
        "tests/conftest.py",
    ]

    assert stateful_probe.support_paths(manifest, changed) == (
        "tests/conftest.py",
        "tests/harness/helper.py",
        "tests/unit/modules/work/conftest.py",
    )
    assert stateful_probe.select(manifest, changed, _present()).support == (
        stateful_probe.support_paths(manifest, changed)
    )


# ---- planning -------------------------------------------------------------------------------


def _plan(*, phase="check", active=(_DOCS,), catalog=(_DOCS, _FULL), text=_SMALL, **overrides):
    reads: list[str] = []
    answer = overrides.pop("invalidated", (("docs", "stateful"), ("src/beadhive/x.py",), ""))

    def read():
        reads.append("manifest")
        return text

    def invalidated(_keys):
        return answer

    kwargs = {
        "enabled": True,
        "phases": ("check", "submit"),
        "manifest_path": "tests/stateful_probe.toml",
        "phase": phase,
        "catalog": catalog,
        "active": active,
        "read_manifest": read,
        "invalidated": invalidated,
        "present": lambda paths: set(paths) - {"tests/test_gone.py"},
        "full_key_seconds": lambda key: 480.0,
    }
    kwargs.update(overrides)
    return stateful_probe.plan(**kwargs), reads


def test_a_phase_off_the_list_or_a_disabled_probe_reads_nothing() -> None:
    for plan, reads in (_plan(phase="molecule"), _plan(enabled=False), _plan(phase=None)):
        assert plan.key is None and plan.lines == () and reads == []


def test_a_tree_without_a_manifest_runs_no_probe_and_says_so() -> None:
    for at_base in (False, None):
        plan, reads = _plan(text=None, base_has_manifest=lambda at_base=at_base: at_base)

        assert plan.key is None and reads == ["manifest"]
        assert plan.lines == (
            "  · stateful-probe: not run — this tree declares no probe "
            "(tests/stateful_probe.toml is absent)",
        )


def test_a_manifest_the_base_has_and_the_tree_lacks_is_a_named_skip_not_borrowed() -> None:
    plan, _reads = _plan(text=None, base_has_manifest=lambda: True)

    assert plan.key is None and not plan.broken and len(plan.lines) == 1
    line = plan.lines[0]
    assert line.startswith("  · stateful-probe: not run — tests/stateful_probe.toml is at the base")
    assert "the change deleted it, or the tree predates it" in line
    assert "not borrowed; refresh the tree from its base" in line


def test_a_git_error_reading_the_manifest_is_a_red_probe_not_a_skip() -> None:
    def unreadable():
        raise stateful_probe.ManifestUnreadable("git cannot list tree 0123456789ab")

    asked: list[str] = []
    plan, _reads = _plan(read_manifest=unreadable, base_has_manifest=lambda: asked.append("b"))

    assert plan.key is not None and plan.key.name == "stateful-probe"
    assert plan.broken == "tests/stateful_probe.toml: git cannot list tree 0123456789ab"
    assert plan.lines == (
        "  ✗ stateful-probe: cannot read the probe manifest tests/stateful_probe.toml: "
        "git cannot list tree 0123456789ab",
    )
    assert asked == []


def test_an_invalid_manifest_is_a_red_probe_not_a_skip() -> None:
    plan, _reads = _plan(text="schema = 9\ncmd = 'x'")

    assert plan.broken and plan.key is not None and plan.key.name == "stateful-probe"
    assert "is invalid: schema must be 1" in plan.lines[0]


def test_a_gate_already_running_the_full_key_needs_no_probe() -> None:
    plan, _reads = _plan(active=(_DOCS, _FULL))

    assert plan.key is None
    assert plan.lines == (
        "  · stateful-probe: not needed — check already runs the full stateful key",
    )


def test_a_change_the_full_key_would_not_run_for_adds_no_stateful_tests() -> None:
    plan, _reads = _plan(invalidated=(("docs",), ("docs/WORK.md",), ""))

    assert plan.key is None
    assert "does not invalidate stateful" in plan.lines[0]


def test_an_invalidated_key_with_nothing_selected_runs_nothing() -> None:
    plan, _reads = _plan(invalidated=(("stateful",), ("justfile",), ""))

    assert plan.key is None
    assert "no changed test module or repo-policy trigger" in plan.lines[0]


def test_an_unsafe_selected_path_is_a_red_probe_naming_it() -> None:
    for changed in (("tests/test_a b.py",), ("tests/test_a b.py", "src/beadhive/x.py")):
        plan, _reads = _plan(invalidated=(("stateful",), changed, ""))

        assert plan.key is not None and plan.broken
        assert "'tests/test_a b.py'" in plan.broken
        assert plan.lines == (
            "  ✗ stateful-probe: 1 selected path(s) cannot be passed as one shell word, so the "
            "probe cannot run them (rename them): 'tests/test_a b.py'",
        )


def test_a_changed_test_support_module_is_reported_not_expanded() -> None:
    changed = ("tests/conftest.py", "tests/harness/helper.py", "tests/test_new.py")
    plan, _reads = _plan(invalidated=(("stateful",), changed, ""))

    assert plan.key is not None
    assert plan.lines[-3:] == (
        "    not expanded: 2 changed test-support module(s); the probe does not run the tests "
        "that import them (the full stateful key does)",
        "      tests/conftest.py",
        "      tests/harness/helper.py",
    )

    plan, _reads = _plan(invalidated=(("stateful",), ("tests/harness/helper.py",), ""))
    assert plan.key is None
    assert "no changed test module or repo-policy trigger" in plan.lines[0]
    assert plan.lines[1].startswith("    not expanded: 1 changed test-support module(s)")


def test_a_manifest_key_missing_from_the_catalog_runs_nothing() -> None:
    plan, _reads = _plan(catalog=(_DOCS,))

    assert plan.key is None and "not in the catalog" in plan.lines[0]


def test_the_selection_becomes_one_required_key_and_reports_its_cost() -> None:
    plan, _reads = _plan(
        invalidated=(("stateful",), ("src/beadhive/x.py", "tests/test_new.py"), ""),
    )

    assert plan.key == AttestKey(
        name="stateful-probe",
        cmd="just stateful-probe tests/test_new.py tests/test_policy.py",
        policy="required",
    )
    assert plan.lines[0] == (
        "  → stateful-probe: 2 test module(s) in place of the full stateful key "
        "(the full stateful key's median is 480s)"
    )
    assert "    policy group repo-policy: 1 module(s)" in plan.lines
    assert "      tests/test_new.py" in plan.lines


# ---- the gate -------------------------------------------------------------------------------


class _Resolver:
    """Invalidates every key whose name is in ``invalidated``; the rest are unaffected."""

    def __init__(self, invalidated, changed):
        self.invalidated = set(invalidated)
        self.changed = tuple(changed)

    def resolve(self, _repo, _base, _head, keys):
        names = [key.name for key in keys]
        hit = tuple(name for name in names if name in self.invalidated)
        return ImpactReceipt(
            backend="paths",
            backend_version="1",
            base_tree="base",
            head_tree="head",
            changed_paths=self.changed,
            unowned_paths=(),
            global_inputs_hit=(),
            invalidated_keys=hit,
            unaffected_keys=tuple(name for name in names if name not in hit),
            evidence={name: KeyEvidence("paths") for name in names},
        )


def _gate(
    monkeypatch,
    *,
    invalidated,
    changed,
    results=None,
    phase="check",
    cfg=None,
    text=_SMALL,
    base_text=None,
    git_fails=False,
    present_extra=(),
):
    attest = AttestConfig.model_validate(
        {
            "keys": [
                {"name": "docs", "cmd": "just attest-docs"},
                {"name": "stateful", "cmd": "just attest-stateful"},
            ]
        }
    )
    ledger = selective_validation.validation_ledger
    monkeypatch.setattr(selective_validation.config, "attest_config", lambda *_: attest)
    monkeypatch.setattr(
        selective_validation,
        "impact_resolver",
        lambda *_a, **_k: _Resolver(invalidated, changed),
    )
    monkeypatch.setattr(selective_validation, "catalog_ok", lambda *_a, **_k: True)
    monkeypatch.setattr(
        selective_validation,
        "historical_costs",
        lambda _entry, keys: {key.name: 480.0 for key in keys if key.name == "stateful"},
    )
    monkeypatch.setattr(ledger, "carry_key_verdict", lambda *_a, **_k: True)
    monkeypatch.setattr(
        ledger,
        "key_verdict",
        lambda _e, rev, key, cfg=None: ledger.KeyVerdict(  # noqa: ARG005
            key.name, rev, "h", ledger.KeyVerdictState.ABSENT
        ),
    )
    files = {
        f"{rev}:tests/stateful_probe.toml": body
        for rev, body in (("head", text), ("base", base_text))
        if body is not None
    }
    present = {"tests/test_policy.py", "tests/test_new.py", *changed, *present_extra}

    def git_out(_repo, *args):
        if git_fails:
            return None
        if args[0] == "show":
            return files.get(args[1])
        if args[0] == "ls-tree":
            rev, paths = args[3], args[5:]
            return "\n".join(path for path in paths if path in present or f"{rev}:{path}" in files)
        raise AssertionError(args)

    monkeypatch.setattr(selective_validation, "_git_out", git_out)
    ran: list[str] = []

    def runner(cmd):
        ran.append(cmd)
        return (results or {}).get(cmd, 0)

    base = {"model": "keys", "profiles": {"check": ["docs"], "submit": ["docs"]}}
    rc = selective_validation.run(
        {},
        cfg or {"work": {"gate": base}},
        base_rev="base",
        head_rev="head",
        repo_path="/repo",
        runner=runner,
        phase=phase,
        legacy_cmd="just legacy",
    )
    return rc, ran


def test_check_runs_the_probe_after_the_profile_keys_and_its_red_blocks(monkeypatch, capsys):
    probe = "just stateful-probe tests/test_new.py tests/test_policy.py"
    rc, ran = _gate(
        monkeypatch,
        invalidated=("docs", "stateful"),
        changed=("src/beadhive/x.py", "tests/test_new.py"),
        results={probe: 1},
    )

    assert rc == 1
    assert ran == ["just attest-docs", probe]
    out = capsys.readouterr().out
    assert "stateful: not required by check" in out
    assert "→ stateful-probe: 2 test module(s) in place of the full stateful key" in out
    assert "✗ stateful-probe: ran red (exit 1)" in out


def test_submit_runs_the_probe_too_and_green_passes(monkeypatch, capsys):
    rc, ran = _gate(
        monkeypatch,
        phase="submit",
        invalidated=("stateful",),
        changed=("src/beadhive/x.py",),
    )

    assert rc == 0
    assert ran == ["just stateful-probe tests/test_policy.py"]
    assert "✓ stateful-probe: ran green" in capsys.readouterr().out


def test_a_docs_only_change_runs_no_stateful_tests_at_check(monkeypatch, capsys):
    rc, ran = _gate(monkeypatch, invalidated=("docs",), changed=("docs/WORK.md",))

    assert rc == 0 and ran == ["just attest-docs"]
    assert "not selected — the change does not invalidate stateful" in capsys.readouterr().out


def test_the_probe_is_off_when_disabled_and_at_phases_off_its_list(monkeypatch, capsys):
    gate = {"model": "keys", "profiles": {"check": ["docs"], "merge": ["docs"]}}
    off = {"work": {"gate": {**gate, "stateful_probe": {"enabled": False}}}}
    rc, ran = _gate(monkeypatch, invalidated=("docs", "stateful"), changed=("src/x.py",), cfg=off)
    assert rc == 0 and ran == ["just attest-docs"]

    rc, ran = _gate(
        monkeypatch,
        phase="merge",
        invalidated=("docs", "stateful"),
        changed=("src/x.py",),
        cfg={"work": {"gate": gate}},
    )
    assert rc == 0 and ran == ["just attest-docs"]
    assert "stateful-probe" not in capsys.readouterr().out


def test_an_invalid_manifest_blocks_the_gate_without_running_a_probe(monkeypatch, capsys):
    rc, ran = _gate(
        monkeypatch, invalidated=("stateful",), changed=("src/x.py",), text="schema = 1"
    )

    assert rc == 1 and ran == []
    assert "the probe manifest tests/stateful_probe.toml is invalid" in capsys.readouterr().out


def test_a_tree_without_the_manifest_passes_with_a_visible_skip(monkeypatch, capsys):
    rc, ran = _gate(monkeypatch, invalidated=("docs", "stateful"), changed=("src/x.py",), text=None)

    assert rc == 0 and ran == ["just attest-docs"]
    assert "· stateful-probe: not run — this tree declares no probe" in capsys.readouterr().out


def test_a_git_error_reading_the_manifest_blocks_the_gate(monkeypatch, capsys):
    rc, ran = _gate(
        monkeypatch, invalidated=("docs", "stateful"), changed=("src/x.py",), git_fails=True
    )

    assert rc == 1 and ran == ["just attest-docs"]
    out = capsys.readouterr().out
    assert "✗ stateful-probe: cannot read the probe manifest tests/stateful_probe.toml" in out
    assert "git cannot list tree head" in out


def test_an_unsafe_selected_path_blocks_the_gate_without_running_a_probe(monkeypatch, capsys):
    rc, ran = _gate(monkeypatch, invalidated=("docs", "stateful"), changed=("tests/test_a b.py",))

    assert rc == 1 and ran == ["just attest-docs"]
    assert "cannot be passed as one shell word" in capsys.readouterr().out


def test_a_probe_that_collected_nothing_is_a_reported_skip_never_a_green(monkeypatch, capsys):
    probe = "just stateful-probe tests/test_new.py tests/test_policy.py"
    rc, ran = _gate(
        monkeypatch,
        invalidated=("docs", "stateful"),
        changed=("src/beadhive/x.py", "tests/test_new.py"),
        results={probe: stateful_probe.NOTHING_RAN},
    )

    assert rc == 0 and ran == ["just attest-docs", probe]
    out = capsys.readouterr().out
    assert "· stateful-probe: nothing to run — the selection collected no test (exit 5)" in out
    assert "stateful-probe: ran green" not in out
    assert "stateful-probe: ran red" not in out


def test_nothing_ran_never_blocks_and_only_for_the_probe() -> None:
    probe = AttestKey(name="stateful-probe", cmd="just stateful-probe x", policy="required")
    other = AttestKey(name="docs", cmd="just attest-docs", policy="required")

    assert selective_validation._blocks(probe, 5) is False
    assert selective_validation._blocks(probe, 1) is True
    assert selective_validation._blocks(other, 5) is True
    assert stateful_probe.nothing_ran("stateful-probe", 5)
    assert not stateful_probe.nothing_ran("stateful-probe", 0)
    assert not stateful_probe.nothing_ran("docs", 5)


def test_a_side_by_side_group_key_with_a_skip_exit_does_not_block() -> None:
    from beadhive.validation_side_by_side import GroupKey

    skip = GroupKey(
        name="stateful-probe", command="c", reservation=None, expected_seconds=1.0, skip_rc=5
    )
    plain = GroupKey(name="docs", command="c", reservation=None, expected_seconds=1.0)

    assert not skip.blocks(5) and skip.blocks(1) and not skip.blocks(0)
    assert plain.blocks(5)


def test_the_probe_is_never_routed(monkeypatch) -> None:
    seen = {}

    def router(_entry, _cfg, *, pending, **_kwargs):
        seen["pending"] = [key.name for key in pending]
        return None

    monkeypatch.setattr(selective_validation, "_gate_router", router)
    rc, ran = _gate(monkeypatch, invalidated=("docs", "stateful"), changed=("src/x.py",))

    assert rc == 0
    assert seen["pending"] == ["docs"]
    assert ran == ["just attest-docs", "just stateful-probe tests/test_policy.py"]


class _RemoteGate:
    """A routed gate that places every key it is handed remotely, green."""

    def __init__(self, keys):
        self.results = {key.name: 0 for key in keys}
        self.local: list[str] = []

    def finish(self, _run_local, stopped, on_red=None):  # noqa: ARG002
        return {}

    def retry_local(self, _name, rc, _rerun):
        return rc

    def close(self):
        pass


def test_a_routed_gate_still_runs_the_probe_here(monkeypatch) -> None:
    routed: list[list[str]] = []

    def router(_entry, _cfg, *, pending, **_kwargs):
        routed.append([key.name for key in pending])
        return object()

    monkeypatch.setattr(selective_validation, "_gate_router", router)
    monkeypatch.setattr(selective_validation, "_start_gate", lambda *args: _RemoteGate(args[6]))
    rc, ran = _gate(monkeypatch, invalidated=("docs", "stateful"), changed=("src/x.py",))

    assert rc == 0
    assert routed == [["docs"]]
    assert ran == ["just stateful-probe tests/test_policy.py"]  # docs ran remotely


def test_the_probe_is_no_check_subset_candidate_and_runs_beside_one(monkeypatch) -> None:
    # bh-xx29pj's check subset and this probe both stay local: a subset key is never routed and
    # the probe is never offered to subset planning (nothing routes it at submit).
    planned: list[list[str]] = []
    routed: list[list[str]] = []

    def subset(_entry, _cfg, _phase, keys, *_args):
        planned.append([key.name for key in keys])
        return {"docs": check_subset.Decision("docs", "just check-subset-docs base", "why")}

    def router(_entry, _cfg, *, pending, **_kwargs):
        routed.append([key.name for key in pending])
        return object()

    monkeypatch.setattr(selective_validation, "_check_subset", subset)
    monkeypatch.setattr(selective_validation, "_gate_router", router)
    rc, ran = _gate(monkeypatch, invalidated=("docs", "stateful"), changed=("src/x.py",))

    assert rc == 0
    assert planned == [["docs"]]
    assert routed == []
    assert ran == ["just check-subset-docs base", "just stateful-probe tests/test_policy.py"]


# ---- configuration --------------------------------------------------------------------------


def test_config_defaults_on_at_check_and_submit_and_layers_per_hive() -> None:
    assert gate_stateful_probe({}, {}) == (True, ("check", "submit"), "tests/stateful_probe.toml")
    entry = {"work": {"gate": {"stateful_probe": {"enabled": False}}}}
    assert gate_stateful_probe({}, entry)[0] is False
    cfg = {"work": {"gate": {"stateful_probe": {"phases": ["review"], "manifest": "x.toml"}}}}
    assert gate_stateful_probe(cfg, {}) == (True, ("review",), "x.toml")


def test_doubtful_config_runs_more_never_less() -> None:
    cfg = {"work": {"gate": {"stateful_probe": {"enabled": "no", "phases": "check"}}}}
    assert gate_stateful_probe(cfg, {}) == (True, ("check", "submit"), "tests/stateful_probe.toml")


def test_config_schema_defaults_and_refuses_an_unknown_phase() -> None:
    probe = GateConfig().stateful_probe
    assert probe.enabled is True and probe.phases == ["check", "submit"]
    with pytest.raises(ValueError, match="unknown work.gate.stateful_probe phase"):
        GateConfig.model_validate({"stateful_probe": {"phases": ["finish"]}})


# ---- this repo's manifest and the two incidents ---------------------------------------------


def _repo_manifest():
    return stateful_probe.parse_manifest(MANIFEST.read_text(encoding="utf-8"))


@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml", "tests/**"])
def test_the_repo_manifest_parses_and_names_existing_policy_tests() -> None:
    manifest = _repo_manifest()

    assert manifest.key == "stateful" and manifest.cmd == "just stateful-probe"
    missing = [
        test for group in manifest.policy for test in group.tests if not (ROOT / test).is_file()
    ]
    assert missing == []
    assert tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["schema"] == 1


# bh-5ctrpz (bh-rcpr76): `git diff --name-only 15350a2c4 2b4c4ea33`.
_INCIDENT_1 = (
    "docs/CONFIGURATION.md",
    "docs/RELEASE-BUMP.md",
    "docs/WORK.md",
    "docs/design/config-consumer-migration-ledger.json",
    "src/beadhive/release.py",
    "src/beadhive/validation_uv_reclaim.py",
    "tests/test_release_flow.py",
    "tests/test_release_push_step2.py",
    "tests/test_validation_uv_reclaim.py",
)

# bh-jur4jg's container before bh-jur4jg.4: the test side of `bf4b493d8..45d1c28c4`.
_INCIDENT_2_TESTS = (
    "tests/fixtures/config_store_binding_baseline.json",
    "tests/fixtures/validation_run_store/recorded_run.json",
    "tests/harness/run_store_fake.py",
    "tests/test_doctor.py",
    "tests/test_doctor_run_store_index.py",
    "tests/test_release_push_tail.py",
    "tests/test_run_store_layout_golden.py",
    "tests/test_validation_migration.py",
    "tests/test_validation_records.py",
    "tests/test_validation_records_manifest_cache.py",
    "tests/test_validation_records_port.py",
    "tests/test_validation_run_store_config.py",
    "tests/test_verdict_index.py",
    "tests/unit/modules/work/test_run_store_boundary.py",
    "tests/unit/modules/work/test_run_store_contract.py",
    "tests/unit/modules/work/test_run_store_fs.py",
    "tests/unit/modules/work/test_run_store_index.py",
)


@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml"])
def test_incident_1_selects_the_private_path_policy() -> None:
    selection = stateful_probe.select(_repo_manifest(), _INCIDENT_1, lambda _path: True)

    assert "tests/test_private_path_policy.py" in selection.tests
    assert "tests/test_validation_uv_reclaim.py" in selection.changed_tests
    assert not any(path.startswith("docs/") for path in selection.tests)


@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml"])
def test_incident_2_selects_both_modules_the_guard_rejected() -> None:
    changed = (*_INCIDENT_2_TESTS, "src/beadhive/private_paths.py")
    selection = stateful_probe.select(_repo_manifest(), changed, lambda _path: True)

    # The 8 doctor run-store-index errors and the run-store index property test.
    assert "tests/test_doctor_run_store_index.py" in selection.changed_tests
    assert "tests/unit/modules/work/test_run_store_index.py" in selection.changed_tests
    assert not any(
        path.startswith(("tests/fixtures/", "tests/harness/")) for path in selection.tests
    )
    assert "private-path-policy" in dict(selection.groups)


# The two landings that went red on a test `bh work check` had not selected (bh-y8on1v):
# bh-ya4lu5 (tree d57f55a4a) and bh-n12eax (tree 92c23661f), by the `src` side of their changes.
@pytest.mark.parametrize(
    "changed, expected",
    [
        (
            ("src/beadhive/work_logic.py", "tests/test_gate_lookup.py"),
            ("tests/test_mcp_strict_bd_reads.py", "tests/test_bd_json_seam.py"),
        ),
        (
            ("packages/beadhive-bd-cli/src/beadhive_bd_cli/gates.py",),
            ("tests/test_gate_lookup.py",),
        ),
        (("src/beadhive/bd.py",), ("tests/test_mcp_strict_bd_reads.py",)),
        (("src/beadhive/retire.py",), ("tests/test_store_init_env_guard.py",)),
    ],
)
@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml", "tests/contracts/**"])
def test_a_change_runs_the_tests_its_landing_went_red_on(changed, expected) -> None:
    assert set(expected) <= set(_run_by_the_recipe(changed))


_BD_BOUNDARY = "tests/test_bd_cli_boundary.py"


def _run_by_the_recipe(changed):
    """What `just stateful-probe` runs for ``changed``: bh's selection, then the recipe's filter."""
    return stateful_only(
        list(stateful_probe.select(_repo_manifest(), changed, lambda _p: True).tests)
    )


# The two late reds (bh-glo8e3.6, bh-semkfu.3) were an unlisted raw `bd` call in a `src` module.
@pytest.mark.parametrize(
    "changed",
    [
        ("src/beadhive/release.py",),
        ("src/beadhive/modules/work/application/new_module.py", "docs/WORK.md"),
        ("src/beadhive/release.py", _BD_BOUNDARY),
    ],
)
@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml", "tests/contracts/**"])
def test_a_src_change_runs_the_raw_bd_boundary_test(changed) -> None:
    assert _BD_BOUNDARY in _run_by_the_recipe(changed)


@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml", "tests/contracts/**"])
def test_a_change_outside_src_does_not_run_the_raw_bd_boundary_test() -> None:
    changed = (
        "crates/beadhive/src/main.rs",
        "docs/WORK.md",
        "justfile",
        "packages/beadhive-bd-cli/src/beadhive_bd_cli/routes.py",
        "scripts/root_composition_tests.py",
        "tests/harness/oracle_corpus.py",
        "tests/test_bd_cli.py",
        _BD_BOUNDARY,
    )

    ran = _run_by_the_recipe(changed)

    assert "tests/test_private_path_policy.py" in ran  # the change does run the probe
    assert _BD_BOUNDARY not in ran


# bh-0c2k1i's container before bh-0c2k1i.5: two tests it changed read the checkout without a
# `reads_repo` marker, and the enforcing guard failed them at finish. Before its refresh from main
# (4608f6425) the container had no manifest and no `stateful-probe` recipe:
# `git diff --name-only f8b77bd83 4608f6425`.
_REPLAY_OLD_CONTAINER = (
    "crates/beadhive/tests/fixtures/config_parity.py",
    "crates/beadhive/tests/native_config_write.rs",
    "crates/beadhive/tests/native_replay.rs",
    "docs/ATTEST-KEYS.md",
    "docs/CONFIGURATION.md",
    "docs/design/config-module-structural-metrics.json",
    "justfile",
    "scripts/rust-check-subset.py",
    "scripts/sccache-pin.sh",
    "src/beadhive/modules/config/contracts.py",
    "src/beadhive/modules/work/application/check_subset.py",
    "src/beadhive/modules/work/application/validation_routing.py",
    "src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json",
    "src/beadhive/schemas/contracts/v2.0.0/inventory.json",
    "src/beadhive/selective_validation.py",
    "tests/fixtures/config_store_binding_baseline.json",
    "tests/harness/oracle_corpus.py",
    "tests/harness/oracle_effects.py",
    "tests/harness/oracle_runner.py",
    "tests/oracle/README.md",
    "tests/test_attest_rust_key.py",
    "tests/test_oracle_corpus.py",
    "tests/test_oracle_effects.py",
    "tests/test_rust_check_subset.py",
    "tests/test_validation_check_subset.py",
)
_REPLAY_UNMARKED = ("tests/test_attest_rust_key.py", "tests/test_rust_check_subset.py")


def _replay_gate(monkeypatch, *, text, results=None):
    return _gate(
        monkeypatch,
        invalidated=("docs", "stateful"),
        changed=_REPLAY_OLD_CONTAINER,
        text=text,
        base_text=MANIFEST.read_text(encoding="utf-8"),
        results=results,
        present_extra=[test for group in _repo_manifest().policy for test in group.tests],
    )


@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml"])
def test_replay_bh_0c2k1i_old_container_is_a_visible_skip_never_a_silent_green(monkeypatch, capsys):
    rc, ran = _replay_gate(monkeypatch, text=None)

    # The base's manifest is not borrowed (its recipe is not in this tree): no probe runs, and the
    # check says why and what to do, instead of passing as if the probe had nothing to say.
    assert rc == 0 and ran == ["just attest-docs"]
    out = capsys.readouterr().out
    assert (
        "· stateful-probe: not run — tests/stateful_probe.toml is at the base but not at this tree"
        in out
    )
    assert "refresh the tree from its base to get the probe" in out
    assert "stateful-probe: ran green" not in out


@pytest.mark.reads_repo(paths=["tests/stateful_probe.toml"])
def test_replay_bh_0c2k1i_refreshed_container_runs_the_two_unmarked_reads_red(monkeypatch, capsys):
    manifest = MANIFEST.read_text(encoding="utf-8")
    selection = stateful_probe.select(_repo_manifest(), _REPLAY_OLD_CONTAINER, lambda _p: True)
    assert set(_REPLAY_UNMARKED) <= set(selection.changed_tests)
    assert selection.support == (
        "tests/harness/oracle_corpus.py",
        "tests/harness/oracle_effects.py",
        "tests/harness/oracle_runner.py",
    )
    probe = " ".join(["just stateful-probe", *selection.tests])

    rc, ran = _replay_gate(monkeypatch, text=manifest, results={probe: 1})

    assert rc == 1 and ran == ["just attest-docs", probe]
    out = capsys.readouterr().out
    assert "✗ stateful-probe: ran red (exit 1)" in out
    assert "    not expanded: 3 changed test-support module(s)" in out
