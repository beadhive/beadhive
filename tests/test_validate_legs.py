"""A leg-split key's parallel legs on GitHub (bh-b0sb1d): ``validate_runner.py leg``,
``legs-combine`` and ``cache-key``, and how their result becomes the key's ONE verdict and
attestation.

No network and no GitHub.  The legs run the repo's real ``attest-rust`` recipe in a throwaway
workspace with a planted ``cargo`` (as ``tests/test_attest_rust_key.py`` does), so the shim, the
leaf partition and a red leg are exercised for real; the verdict and the attestation are built by
the validator's own writers.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import validate_runner as runner

from beadhive.bootstrap import remote_attestation_writer as writer
from beadhive.bootstrap import remote_validation as cli
from beadhive.modules.work.application import trust_policy
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain import remote_validation as contract

ROOT = Path(__file__).resolve().parents[1]
JUSTFILE = ROOT / "justfile"
RUST_ENV = ROOT / "scripts" / "rust-env.sh"
LEAVES = ["rust-fmt-check", "rust-lint", "rust-test", "bd-api-v0-client-check", "rust-deny"]
#: What each leaf makes the planted cargo (and cargo-deny) log in a throwaway workspace.
CALLS = {
    "rust-fmt-check": ["+nightly-2026-08-01 fmt --all -- --check"],
    "rust-lint": ["clippy --workspace --all-targets -- -D warnings"],
    "rust-test": ["test --workspace"],
    "bd-api-v0-client-check": ["run --locked -q -p bd-api-v0-client-gen"],
    "rust-deny": ["deny --version", "deny check"],
}
UNFENCED = "architecture-contracts docs rust unit"
SEED_IDENTITY = (
    "https://github.com/beadhive/beadhive/.github/workflows/validate-seed.yml@refs/heads/main"
)
TREE, SHA = "f" * 40, "e" * 40
WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
REPOSITORY, RUN_ID = "example/example", 77
SIGNER = {
    "environment": "github-hosted",
    "os": "Linux",
    "arch": "X64",
    "image": {"name": "ubuntu24", "version": "20261201.1", "digest": None},
    "runner_version": None,
    "label": None,
}

needs_just = pytest.mark.skipif(shutil.which("just") is None, reason="just is not installed")
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
reads_recipe = pytest.mark.reads_repo(paths=["justfile", "scripts/rust-env.sh"])


def _executable(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A throwaway Cargo workspace carrying the repo's justfile, with a planted cargo on PATH.

    Returns ``(workspace, cargo log, fail)``: ``fail(word)`` makes the planted cargo exit 1 on
    any call whose arguments include ``word``.
    """
    ws = tmp_path / "ws"
    (ws / "scripts").mkdir(parents=True)
    (ws / "Cargo.toml").write_text("[workspace]\nmembers = []\n")
    shutil.copy(JUSTFILE, ws / "justfile")
    shutil.copy(RUST_ENV, ws / "scripts" / "rust-env.sh")
    (ws / "rustfmt-nightly.toml").write_text('date = "2026-08-01"\n')
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "cargo.log"
    fail_file = tmp_path / "fail-on"
    fail_file.write_text("")
    check = (
        f'w="$(cat "{fail_file}")"\n'
        'if [ -n "$w" ]; then case " $* " in *" $w "*) exit 1;; esac; fi\n'
    )
    _executable(bin_dir / "cargo", f'echo "$*" >> "{log}"\n{check}')
    _executable(bin_dir / "cargo-deny", f'echo "deny $*" >> "{log}"\n')
    _executable(bin_dir / "mise", "exit 1\n")
    for name in ("RUSTC_WRAPPER", "CARGO_INCREMENTAL", "CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("BH_TEST_REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.chdir(ws)
    return ws, log, lambda word: fail_file.write_text(word)


def _leg(tmp_path: Path, leg: int, legs: int, *extra: str) -> tuple[int, dict]:
    out = tmp_path / "legs" / f"leg-{runner.leg_label('rust', leg, legs)}"
    argv = ["leg", "--key", "rust", "--leg", str(leg), "--legs", str(legs), "--out", str(out)]
    argv += ["--tree", TREE, "--sha", SHA, "--not-applicable-keys", UNFENCED]
    argv += ["--tmpdir", str(tmp_path / "t"), *extra]
    code = runner.main(argv)
    document = json.loads((out / runner.LEG_FILE).read_text()) if code == 0 else {}
    return code, document


def _run_legs(tmp_path: Path, log: Path, legs: int) -> dict[int, tuple[dict, list[str]]]:
    """Run every leg in turn; each leg's document and the cargo calls it made."""
    found: dict[int, tuple[dict, list[str]]] = {}
    for leg in range(1, legs + 1):
        log.write_text("")
        code, document = _leg(tmp_path, leg, legs)
        assert code == 0
        found[leg] = (document, log.read_text().splitlines())
    return found


def _combine(tmp_path: Path, legs: int, **changes) -> dict:
    arguments = {"key": "rust", "legs": legs, "tree": TREE, "sha": SHA} | changes
    return runner.legs_report(tmp_path / "legs", **arguments)


# ---- the leaves and their partition ----------------------------------------------------------


@pytest.mark.reads_repo(paths=["justfile"])
@needs_just
def test_the_rust_keys_leaves_are_its_recipes_five_just_lines(tmp_path, monkeypatch):
    # A dry run only parses the justfile, so run just on a copy outside the checkout: a just
    # started in the checkout counts as a whole-tree read.
    (tmp_path / "justfile").write_text(JUSTFILE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    listing = runner.just_dry_run("attest-rust", {**os.environ, "PATH": os.environ["PATH"]})
    assert runner.recipe_leaves(listing) == LEAVES


@pytest.mark.parametrize("legs", [2, 3, 5, 7])
def test_the_index_rule_partitions_the_leaves(legs):
    shares = [runner.assign_leaves(LEAVES, leg, legs) for leg in range(1, legs + 1)]
    assert Counter(leaf for share in shares for leaf in share) == Counter(LEAVES)
    assert shares[0][0] == LEAVES[0]


def test_only_unindented_bare_just_lines_are_leaves():
    listing = "set -e\njust a\nif x; then\n    just b\nfi\njust c --flag\njust a\njust d\n"
    assert runner.recipe_leaves(listing) == ["a", "d"]


def test_the_runner_and_the_plan_name_a_leg_alike():
    assert runner.leg_label("rust", 2, 5) == writer.leg_label("rust", 2, 5) == "rust-leg-2-of-5"


# ---- the legs run the real recipe in a throwaway workspace -----------------------------------


@reads_recipe
@needs_just
@needs_bash
def test_five_legs_run_one_leaf_each_and_together_run_the_whole_recipe(tmp_path, workspace):
    _, log, _ = workspace
    found = _run_legs(tmp_path, log, 5)
    for leg, (document, calls) in found.items():
        leaf = LEAVES[leg - 1]
        assert calls == CALLS[leaf], leg
        assert document["assigned"] == document["ran"] == [leaf]
        assert document["leaves"] == LEAVES and document["rc"] == 0
        assert (document["tree"], document["sha"]) == (TREE, SHA)
        assert document["cache_mode"] == "none" and document["junit_expected"] is False
    report = _combine(tmp_path, 5)
    assert report["ok"] and report["rc"] == 0 and report["problems"] == []
    assert report["cache_mode"] == "none"


@reads_recipe
@needs_just
@needs_bash
def test_two_legs_run_exactly_the_sequential_recipes_calls(tmp_path, workspace):
    ws, log, _ = workspace
    found = _run_legs(tmp_path, log, 2)
    assert found[1][0]["ran"] == ["rust-fmt-check", "rust-test", "rust-deny"]
    assert found[2][0]["ran"] == ["rust-lint", "bd-api-v0-client-check"]
    log.write_text("")
    subprocess.run(["just", "attest-rust"], cwd=ws, check=True, capture_output=True)
    sequential = log.read_text().splitlines()
    assert Counter(found[1][1] + found[2][1]) == Counter(sequential)
    assert _combine(tmp_path, 2)["ok"]


@reads_recipe
@needs_just
@needs_bash
def test_a_leg_with_no_leaf_runs_nothing_but_leg_one_always_runs(tmp_path, workspace):
    _, log, _ = workspace
    found = _run_legs(tmp_path, log, 7)
    assert found[6] == (found[6][0], []) and found[6][0]["assigned"] == []
    assert found[7][1] == [] and found[7][0]["rc"] == 0
    assert found[1][1] == CALLS["rust-fmt-check"]
    assert _combine(tmp_path, 7)["ok"]


@reads_recipe
@needs_just
@needs_bash
def test_a_red_leg_makes_the_key_red_its_one_verdict_and_its_one_attestation(tmp_path, workspace):
    """Acceptance row 2: a red leg makes the key red, and the key still has one verdict and one
    attestation."""
    _, log, fail = workspace
    fail("clippy")
    found = _run_legs(tmp_path, log, 5)
    assert [found[leg][0]["rc"] for leg in range(1, 6)] == [0, found[2][0]["rc"], 0, 0, 0]
    assert found[2][0]["rc"] != 0
    out = tmp_path / "combined"
    proof = tmp_path / "fence" / "fence-proof.json"
    outputs = tmp_path / "outputs"
    argv = ["legs-combine", "--key", "rust", "--legs", "5", "--legs-dir", str(tmp_path / "legs")]
    argv += ["--tree", TREE, "--sha", SHA, "--out", str(out), "--proof", str(proof)]
    argv += ["--not-applicable-keys", UNFENCED, "--github-output", str(outputs)]
    assert runner.main(argv) == 0
    lines = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
    assert lines["rc"] == str(found[2][0]["rc"]) and lines["legs_ok"] == "false"
    assert json.loads(proof.read_text())["state"] == "not-applicable"
    combined_log = (out / runner.KEY_LOG).read_text()
    assert all(f"===== {runner.leg_label('rust', leg, 5)} =====" in combined_log for leg in (1, 5))

    attestation = _key_attestation(tmp_path, rc=int(lines["rc"]), log=out / runner.KEY_LOG)
    assert attestation["outcome"] == "fail" and attestation["exit_code"] == found[2][0]["rc"]
    assert attestation["shards"]["count"] == 1 and attestation["key"] == "rust"


@reads_recipe
@needs_just
@needs_bash
def test_a_deeper_call_of_a_skipped_leaf_still_runs(tmp_path, workspace):
    """The shim sees only the key recipe's own lines: a leaf that itself calls another leaf's
    recipe gets the real ``just`` (the shim is off PATH below the first level)."""
    ws, _, _ = workspace
    marker = tmp_path / "deep.log"
    (ws / "justfile").write_text(
        "attest-rust:\n    just one\n    just two\n\n"
        f"one:\n    echo one >> {marker}\n    just two\n\n"
        f"two:\n    echo two >> {marker}\n"
    )
    code, document = _leg(tmp_path, 1, 2)
    assert code == 0 and document["assigned"] == ["one"] and document["rc"] == 0
    assert marker.read_text().splitlines() == ["one", "two"]  # two ran once, from inside one


def test_a_key_the_validator_fences_never_runs_as_legs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BH_TEST_REPORT_DIR", str(tmp_path / "reports"))
    argv = ["leg", "--key", "stateful", "--leg", "1", "--legs", "2", "--out", str(tmp_path / "o")]
    assert runner.main([*argv, "--not-applicable-keys", UNFENCED]) == 2
    assert "runs unfenced" in capsys.readouterr().err
    assert runner.main(["leg", "--key", "rust", "--leg", "3", "--legs", "2", "--out", "o"]) == 2


@needs_just
def test_a_key_that_runs_pytest_is_sharded_by_tests_never_by_legs(tmp_path, monkeypatch, capsys):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "justfile").write_text(
        "attest-unit:\n    just lint\n    python scripts/pytest_with_report.py tests\n\n"
        "lint:\n    true\n"
    )
    monkeypatch.setenv("BH_TEST_REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.chdir(ws)
    argv = ["leg", "--key", "unit", "--leg", "1", "--legs", "2", "--out", str(tmp_path / "o")]
    argv += ["--not-applicable-keys", UNFENCED, "--tmpdir", str(tmp_path / "t")]
    assert runner.main(argv) == 2
    assert "never by legs" in capsys.readouterr().err


# ---- legs-combine is data only and fails closed ----------------------------------------------


def _plant(tmp_path: Path, legs: int, **changes_by_leg) -> None:
    for leg in range(1, legs + 1):
        document = {
            "schema": runner.LEG_SCHEMA,
            "key": "rust",
            "leg": leg,
            "legs": legs,
            "leaves": LEAVES,
            "assigned": runner.assign_leaves(LEAVES, leg, legs),
            "ran": runner.assign_leaves(LEAVES, leg, legs),
            "rc": 0,
            "wall_seconds": float(leg),
            "junit_expected": False,
            "cache_mode": "none",
            "tree": TREE,
            "sha": SHA,
        }
        change = changes_by_leg.get(f"leg{leg}")
        folder = tmp_path / "legs" / f"leg-{runner.leg_label('rust', leg, legs)}"
        if change == "missing":
            continue
        folder.mkdir(parents=True, exist_ok=True)
        (folder / runner.LEG_FILE).write_text(json.dumps(document | (change or {})))


def test_green_legs_combine_to_one_green_result_with_the_slowest_wall(tmp_path):
    _plant(tmp_path, 3)
    report = _combine(tmp_path, 3)
    assert report == report | {"rc": 0, "ok": True, "wall_seconds": 3.0, "cache_mode": "none"}
    assert report["leaves"] == LEAVES and report["failed_legs"] == []


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"leg2": "missing"}, "artifact is missing"),
        ({"leg2": {"key": "docs"}}, "another key or leg"),
        ({"leg3": {"leg": 1}}, "another key or leg"),
        ({"leg1": {"tree": "0" * 40}}, "candidate tree"),
        ({"leg2": {"leaves": ["rust-lint"], "assigned": []}}, "disagree on the recipe's leaves"),
        ({"leg2": {"assigned": ["rust-deny"]}}, "not the index rule's"),
        ({"leg1": {"junit_expected": True}}, "never expects JUnit"),
        ({"leg1": {"cache_mode": "restored"}}, "cache_mode"),
        # a restore-verified leg must name its one verified seed entry (bh-envkyx)
        ({"leg1": {"cache_mode": "restore-verified"}}, "names no exact entry"),
        ({"leg1": {"rc": "0"}}, "not an exit code"),
        ({"leg1": {"schema": 2}}, "not a leg document"),
    ],
)
def test_a_missing_foreign_or_inconsistent_leg_is_an_error_never_a_pass(tmp_path, changes, problem):
    _plant(tmp_path, 3, **changes)
    report = _combine(tmp_path, 3)
    assert report["rc"] is None and report["ok"] is False
    assert any(problem in item for item in report["problems"]), report["problems"]


def test_a_real_failure_stays_fail_even_beside_a_missing_leg(tmp_path):
    _plant(tmp_path, 3, leg2={"rc": 101}, leg3="missing")
    report = _combine(tmp_path, 3)
    assert report["rc"] == 101 and report["failed_legs"] == [2] and not report["ok"]


def test_the_first_failing_leg_in_leg_order_gives_the_exit_code(tmp_path):
    _plant(tmp_path, 3, leg3={"rc": 2}, leg2={"rc": 101})
    assert _combine(tmp_path, 3)["rc"] == 101


# ---- the compile cache: keyed on the lockfile and toolchain, and never decides a verdict ------


def test_the_cache_key_follows_the_lockfile_the_toolchain_and_the_leg(tmp_path):
    (tmp_path / "Cargo.lock").write_text("lock 1\n")
    (tmp_path / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.92"\n')

    def key(**changes):
        arguments = {"key": "rust", "leg": 3, "legs": 5, "rustc_version": "rustc 1.92.0"}
        arguments |= {"os_name": "Linux", "arch": "X64"} | changes
        return runner.compile_cache_key(tmp_path, **arguments)

    base = key()
    assert base.startswith("bh-validate-rust-leg-3-of-5-linux-x64-toolchain-")
    assert key() == base  # exact and stable: the restore uses no prefix fallback
    assert key(rustc_version="rustc 1.93.0") != base
    assert key(leg=2) != base
    (tmp_path / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.93"\n')
    toolchain_changed = key()
    assert toolchain_changed != base
    (tmp_path / "Cargo.lock").write_text("lock 2\n")
    assert key() not in (base, toolchain_changed)
    (tmp_path / "Cargo.lock").unlink()
    assert key() is None  # no lockfile: no cache at all


def test_the_cache_key_cli_reports_the_key_or_disabled(tmp_path, capsys):
    argv = ["cache-key", "--key", "rust", "--leg", "1", "--legs", "5", "--checkout", str(tmp_path)]
    assert runner.main(argv) == 0
    assert "enabled=false" in capsys.readouterr().out
    (tmp_path / "Cargo.lock").write_text("lock\n")
    assert runner.main(argv) == 0
    out = capsys.readouterr().out
    assert "enabled=true" in out and "cache_key=bh-validate-rust-leg-1-of-5-" in out


#: A verified seed entry of a leg (``validate_leg_seed.py settle``'s ``cache_entry``).
MANIFEST = "e" * 64


def _entry(leg: int, legs: int = 2, manifest: str = MANIFEST) -> dict:
    key = f"bh-validate-{runner.leg_label('rust', leg, legs)}-linux-x64-toolchain-{'1' * 24}"
    return {"key": f"{key}-lock-{'2' * 24}", "exact": True, "manifest_sha256": manifest}


def _rule(seed_identity: str = SEED_IDENTITY):
    """What ``_cache`` reads of a trust entry: its ``pins.seed_identity``."""
    return SimpleNamespace(pins=SimpleNamespace(seed_identity=seed_identity))


def _leg_cache(mode: str, leg: int) -> dict:
    return {
        "cache_mode": mode,
        "cache_entries": [_entry(leg)] if mode == "restore-verified" else [],
    }


@pytest.mark.parametrize(
    ("modes", "combined", "counts"),
    [
        (("none", "none"), "none", True),
        (("none", "save"), "save", False),
        (("save", "restore-unverified"), "restore-unverified", False),
        # Amendment LC, LC.3: a restore verified against a signed seed counts, beside a cold leg
        (("restore-verified", "none"), "restore-verified", True),
        (("restore-verified", "restore-verified"), "restore-verified", True),
        # ...but never beside a leg that restored unverified or saved
        (("restore-verified", "restore-unverified"), "restore-unverified", False),
        (("save", "restore-verified"), "save", False),
    ],
)
def test_only_none_and_restore_verified_legs_count(tmp_path, modes, combined, counts):
    """A cold cache (``none``) and a restore verified against a signed seed manifest
    (``restore-verified``) are what the verifier counts; a leg that restored unverified or
    saved is recorded as such and the verifier's cache check refuses it, so a cache can make a
    run faster but never decides whether a verdict counts (trust ADR 1, condition 9; LC.3)."""
    _plant(tmp_path, 2, leg1=_leg_cache(modes[0], 1), leg2=_leg_cache(modes[1], 2))
    report = _combine(tmp_path, 2)
    assert report["ok"] and report["rc"] == 0  # the outcome itself never depends on the cache
    assert report["cache_mode"] == combined
    verified = [_entry(i + 1) for i, mode in enumerate(modes) if mode == "restore-verified"]
    assert report["cache_entries"] == (verified if combined == "restore-verified" else [])
    attestation = _key_attestation(
        tmp_path, rc=0, log=None, cache_mode=combined, cache_entries=report["cache_entries"]
    )
    assert attestation["outcome"] == "pass"
    (shard,) = attestation["cache"]["shards"]
    assert shard["mode"] == combined
    assert shard["manifests"] == [e["manifest_sha256"] for e in report["cache_entries"]]
    check = trust_policy._cache(attestation, _rule())
    assert check.ok is counts, check.detail


def test_restore_verified_stops_counting_when_seed_identity_is_removed(tmp_path):
    """LC.5 rollback: with no ``seed_identity`` pinned only ``none`` counts, so a stored
    ``restore-verified`` record stops counting at its next re-verification."""
    _plant(tmp_path, 2, leg1=_leg_cache("restore-verified", 1))
    report = _combine(tmp_path, 2)
    attestation = _key_attestation(
        tmp_path,
        rc=0,
        log=None,
        cache_mode="restore-verified",
        cache_entries=report["cache_entries"],
    )
    assert trust_policy._cache(attestation, _rule()).ok
    refused = trust_policy._cache(attestation, _rule(""))
    assert not refused.ok and "seed_identity" in refused.detail


def test_a_restore_verified_shard_without_a_manifest_never_counts():
    document = {
        "cache": {
            "signer": "none",
            "shards": [{"index": 1, "mode": "restore-verified", "manifests": []}],
        }
    }
    check = trust_policy._cache(document, _rule())
    assert not check.ok and "no seed manifest" in check.detail


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"cache_mode": "restore-verified", "cache_entries": []}, "names no exact entry"),
        (
            {"cache_mode": "restore-verified", "cache_entries": [_entry(2)]},
            "names no exact entry",
        ),  # leg 1 naming leg 2's key
        (
            {"cache_mode": "restore-verified", "cache_entries": [_entry(1) | {"exact": False}]},
            "names no exact entry",
        ),
        (
            {"cache_mode": "restore-verified", "cache_entries": [_entry(1, manifest="E" * 64)]},
            "names no exact entry",
        ),
        ({"cache_mode": "none", "cache_entries": [_entry(1)]}, "only a restore-verified leg"),
        ({"cache_mode": "restore-unverified", "cache_entries": [_entry(1)]}, "only a restore"),
    ],
)
def test_a_leg_documents_cache_entries_must_match_its_mode(tmp_path, change, problem):
    _plant(tmp_path, 2, leg1=change)
    report = _combine(tmp_path, 2)
    assert not report["ok"] and report["rc"] is None  # inconsistent: an error, never a pass
    assert any(problem in p for p in report["problems"]), report["problems"]


def test_a_leg_document_without_cache_entries_reads_as_none(tmp_path):
    """Leg documents written before the field existed carry no ``cache_entries``."""
    _plant(tmp_path, 2)
    for path in (tmp_path / "legs").glob("*/leg.json"):
        document = json.loads(path.read_text())
        document.pop("cache_entries", None)
        path.write_text(json.dumps(document))
    report = _combine(tmp_path, 2)
    assert report["ok"] and report["cache_mode"] == "none" and report["cache_entries"] == []


def test_the_leg_records_its_one_verified_entry_and_refuses_a_mismatch():
    key = _entry(1)["key"]
    assert runner.leg_cache_entries("restore-verified", f"{key}={MANIFEST}") == [_entry(1)]
    assert runner.leg_cache_entries("none", None) == []
    assert runner.leg_cache_entries("none", "") == []
    for mode, entry in [
        ("restore-verified", None),
        ("restore-verified", key),
        ("restore-verified", f"{key}={'z' * 64}"),
        ("restore-verified", f"other-key={MANIFEST}"),
        ("none", f"{key}={MANIFEST}"),
    ]:
        with pytest.raises(runner.RunnerError):
            runner.leg_cache_entries(mode, entry)


def test_legs_combine_writes_the_keys_cache_file(tmp_path):
    _plant(tmp_path, 2, leg2=_leg_cache("restore-verified", 2))
    out = tmp_path / "run"
    argv = ["legs-combine", "--key", "rust", "--legs", "2", "--legs-dir", str(tmp_path / "legs")]
    argv += ["--tree", TREE, "--sha", SHA, "--out", str(out), "--not-applicable-keys", UNFENCED]
    assert runner.main(argv) == 0
    cache = json.loads((out / runner.LEGS_CACHE_FILE).read_text())
    assert cache == {"mode": "restore-verified", "entries": [_entry(2)]}


# ---- the one verdict and the one attestation -------------------------------------------------


def _key_attestation(
    tmp_path: Path,
    *,
    rc: int,
    log: Path | None,
    cache_mode: str = "none",
    cache_entries: list | None = None,
) -> dict:
    """The combine job's verdict (the validator's verdict CLI) folded into the rust key's one
    attestation by the attestation writer, as the attest job would."""
    request = contract.parse_request(
        {
            "schema": 1,
            "tree": TREE,
            "commit": SHA,
            "bead": "bh-x",
            "requester": "dev/planted",
            "keys": [{"key": "rust", "shards": 1}],
            "max_parallel": 4,
        }
    )
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request.to_json()))
    proof = tmp_path / "na-proof.json"
    runner.write_not_applicable_proof(proof)
    out = tmp_path / "verdict"
    argv = ["verdict", "--request", str(request_file), "--key", "rust", "--index", "1"]
    argv += ["--count", "1", "--tree", TREE, "--sha", SHA, "--repository", REPOSITORY]
    argv += ["--run-id", str(RUN_ID), "--run-attempt", "1", "--wall-seconds", "5"]
    argv += ["--exit-code", str(rc), "--no-junit", "--out", str(out), "--backend", "gh-fast"]
    argv += ["--v2", "--producer-backend", "gh-fast", "--fence-proof", str(proof)]
    argv += ["--not-applicable-keys", UNFENCED, "--cache-mode", cache_mode]
    if cache_entries is not None:
        cache_file = tmp_path / "cache.json"
        cache_file.write_text(json.dumps({"mode": cache_mode, "entries": cache_entries}))
        argv += ["--cache-entries", str(cache_file)]
    if log is not None:
        argv += ["--key-log", str(log)]
    assert cli.main(argv) == 0
    data = (out / "verdict-v2-rust-1-of-1.json").read_bytes()
    env = {
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_REPOSITORY_ID": "1297186619",
        "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/{WORKFLOW_PATH}@refs/heads/main",
        "GITHUB_WORKFLOW_SHA": "a" * 40,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_RUN_ID": str(RUN_ID),
        "GITHUB_RUN_ATTEMPT": "1",
    }
    return writer.build_key_attestation(
        request,
        request.keys[0],
        candidate={"commit": SHA, "tree": TREE},
        corr="0f6b6c1e-3c1d-4c43-9a43-1b1d0c7e5a10",
        backend="gh-fast",
        wrapper="c" * 40,
        shard_files={1: data},
        shard_reports={1: {}},
        collect=None,
        workflow=writer.workflow_from_env(env),
        validator={"digest": "d" * 64, "paths": [WORKFLOW_PATH]},
        signer=SIGNER,
        created_at="2026-12-20T00:00:00Z",
        merged_junit=tmp_path / "junit-rust.xml",
        fence_not_applicable=True,
    )


def test_the_combined_verdict_is_the_keys_one_attestation(tmp_path):
    attestation = _key_attestation(tmp_path, rc=0, log=None)
    signed.parse_remote_attestation(attestation)
    assert attestation["outcome"] == "pass" and attestation["cmd"] == "just attest-rust"
    assert attestation["shards"]["count"] == 1
    assert attestation["fence"]["state"] == "not-applicable"
    assert attestation["cache"] == {
        "signer": "none",
        "shards": [{"index": 1, "mode": "none", "manifests": []}],
    }
