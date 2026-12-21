#!/usr/bin/env python3
"""Fast pre-check: is every checked-in generated evidence artifact current for this checkout?

Stale generated evidence was the most common red result of the stateful lane (bh-2kodj): a
config dependency ledger, structural-metrics file, module-evidence count, or native impact
owner that a change forgot to regenerate was discovered only by a test 12-15 minutes into the
lane. Every check here is a generator's own ``--check`` mode (or the same invariant its test
asserts), run concurrently, so the whole pre-check costs roughly its slowest generator (~20 s).

It is an EARLY WARNING, not a gate step: the authoritative tests and the architecture recipe
still run in their lanes. On drift it names the generator to re-run, so the fix is mechanical.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESIGN = Path("docs/design")
LEDGER = DESIGN / "config-consumer-migration-ledger.json"
METRICS = DESIGN / "config-module-structural-metrics.json"
EVIDENCE = DESIGN / "config-module-evidence.json"
#: The authoritative config evidence tests. They only read the checkout (and its git history).
EVIDENCE_TESTS = (
    "tests/unit/modules/config/test_dependency_ledger.py",
    "tests/unit/modules/config/test_structural_metrics.py",
    "tests/unit/modules/config/test_module_evidence.py",
)


@dataclass(frozen=True)
class Outcome:
    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class Check:
    """One generated artifact, how to test its currency, and how to regenerate it."""

    name: str
    artifact: str
    regenerate: str
    run: Callable[[Path], Outcome]


def _command(*argv: str) -> Callable[[Path], Outcome]:
    """A generator ``--check`` subprocess; any non-zero exit is drift."""

    def run(root: Path) -> Outcome:
        result = subprocess.run(
            [sys.executable, *argv],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        detail = "\n".join(
            line for line in (result.stdout + result.stderr).splitlines() if line.strip()
        )
        return Outcome(result.returncode == 0, detail)

    return run


#: The first ``E`` line of a failure (the assertion or exception), not the diff under it.
_ASSERTION_HEADLINE = re.compile(r"E +(assert |[\w.]*(Error|Exception)\b)")


def pytest_failure_detail(output: str) -> str:
    """The failing test ids, then one headline per failure, from ``pytest --tb=short`` output.

    The ledger diffs run to thousands of lines and :func:`report` prints only the first few, so
    the diffs are dropped. Output with neither (pytest did not get as far as a test) is
    returned whole.
    """
    lines = [line for line in output.splitlines() if line.strip()]
    failed = [line for line in lines if line.startswith(("FAILED ", "ERROR "))]
    headlines = [line for line in lines if _ASSERTION_HEADLINE.match(line)]
    return "\n".join(failed + headlines or lines)


def _evidence_tests(root: Path) -> Outcome:
    """Run :data:`EVIDENCE_TESTS` in the fence (``scripts/isolate --profile gate``), like every
    other test run here."""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "scripts/isolate",
            "--profile",
            "gate",
            "--",
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            *EVIDENCE_TESTS,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return Outcome(result.returncode == 0, pytest_failure_detail(result.stdout + result.stderr))


#: The current config fan-in counts, keyed by where the evidence document once committed them.
#: Each is measured live by ``scripts/config_dependency_ledger.py --check`` and never committed: a
#: committed copy is one shared line that every importer-removing change rewrites, so two
#: sibling changes conflicted textually, or merged into a stale number (bh-q1xyzo). The ledger
#: commits only the ceiling list each count must stay within (bh-j926ql).
DERIVED_COUNTS = (
    (("fan_in", "production_config_importers_after"), "production_config_importers"),
    (("fan_in", "production_config_schema_importers_after"), "production_config_schema_importers"),
    (("static_test_blast_radius", "exact_ast_files_after"), "test_config_importers"),
)


def module_evidence_errors(evidence: dict, ledger: dict, metrics: dict) -> list[str]:
    """The invariants ``test_config_module_evidence_matches_checked_ledgers`` asserts, phrased
    as the exact edit that restores them.

    The evidence document commits no current count: each one is measured live against the
    checked dependency ledger's ceiling list, so a stale or hand-merged number cannot exist.
    """
    ceilings = ledger.get("ceilings") or {}
    errors = []
    for (section, field), source in DERIVED_COUNTS:
        if field in (evidence.get(section) or {}):
            errors.append(
                f"{EVIDENCE}: delete {section}.{field}; the current count is measured live "
                f"against ceilings.{source} in {LEDGER} at check time"
            )
        if not isinstance(ceilings.get(source), list):
            errors.append(f"{LEDGER}: ceilings.{source} must be a list")
    baseline = evidence.get("baseline_revision")
    if (metrics.get("before") or {}).get("revision") != baseline:
        errors.append(f"{METRICS}: before.revision must equal {EVIDENCE} baseline_revision")
    return errors


def _module_evidence(root: Path) -> Outcome:
    try:
        documents = [
            json.loads((root / path).read_text(encoding="utf-8"))
            for path in (EVIDENCE, LEDGER, METRICS)
        ]
    except (OSError, ValueError) as exc:
        return Outcome(False, f"cannot read config evidence: {exc}")
    errors = module_evidence_errors(*documents)
    return Outcome(not errors, "\n".join(errors))


@cache
def _root_composition():
    """The ``scripts/root_composition_tests.py`` module, loaded once by path."""
    path = Path(__file__).with_name("root_composition_tests.py")
    spec = importlib.util.spec_from_file_location("_root_composition_tests", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _package_tests_registered(root: Path) -> Outcome:
    """``root_composition_tests.py --validate-only``, in process: pure and no pytest.

    A leaf that adds a root test importing a workspace package without a ``PACKAGE_TESTS``
    registry line (``beadhive.adapters.impact_paths``) otherwise fails only in the stateful
    ``root-composition`` lane, after its own check was green (bh-8e0thu).
    """
    try:
        _root_composition().validate(root)
    except SystemExit as exc:
        return Outcome(False, str(exc.code))
    return Outcome(True)


CHECKS: tuple[Check, ...] = (
    Check(
        "config dependency ledger",
        str(LEDGER),
        "uv run python scripts/config_dependency_ledger.py (tightens, never raises). A new "
        "importer or patch point instead reads config through beadhive.config_consumer_ports "
        "or a CapabilitySettings fixture, or raises its ceiling with --admit as a reviewed change",
        _command("scripts/config_dependency_ledger.py", "--check"),
    ),
    Check(
        "config structural metrics",
        str(METRICS),
        "uv run python scripts/config_module_metrics.py",
        _command("scripts/config_module_metrics.py", "--check"),
    ),
    Check(
        "config module evidence",
        str(EVIDENCE),
        f"delete the named field: {EVIDENCE} commits no current count (measured live against "
        f"the ceilings in {LEDGER})",
        _module_evidence,
    ),
    Check(
        "config evidence assertions",
        "literals pinned by the config evidence tests (fan-in ceiling, metric invariants)",
        "any generator named above first. If this is still red, edit the pinned literal the "
        "failing assertion names, as a reviewed change. Do not raise the production config "
        "importer ceiling to fit: use beadhive.config_consumer_ports instead of importing "
        "beadhive.config",
        _evidence_tests,
    ),
    Check(
        "attest catalog snapshot",
        "docs/design/attest-catalog-snapshot-v1.json",
        "uv run python scripts/generate_attest_catalog_snapshot.py --write",
        _command("scripts/generate_attest_catalog_snapshot.py", "--check"),
    ),
    Check(
        "native impact map",
        "work.attest.keys selectors (committed attest catalog snapshot)",
        "add an owning paths selector for every listed path (bh config, scope fleet), regenerate "
        "the snapshot with scripts/generate_attest_catalog_snapshot.py --write, then "
        "uv run python scripts/check_native_impact_map.py",
        _command("scripts/check_native_impact_map.py"),
    ),
    Check(
        "operation catalog",
        "latest wire release catalog",
        "just wire-publish",
        _command("scripts/render_operation_catalog.py", "--check"),
    ),
    Check(
        "transport inventory",
        "docs/design/transport-projection-inventory-v1.json",
        "uv run python scripts/render_transport_inventory.py",
        _command("scripts/render_transport_inventory.py", "--check"),
    ),
    Check(
        "module inventory",
        "docs/design/module-inventory-v1.json",
        "uv run python scripts/render_module_inventory.py",
        _command("scripts/render_module_inventory.py", "--check"),
    ),
    Check(
        "daemon OpenAPI",
        "checked daemon OpenAPI document",
        "uv run python -m beadhive.daemon_openapi --write",
        _command("-m", "beadhive.daemon_openapi", "--check"),
    ),
    Check(
        "gateway contract",
        "checked gateway contract",
        "uv run python -m beadhive.gateway_contract --write",
        _command("-m", "beadhive.gateway_contract", "--check"),
    ),
    Check(
        "root composition registry",
        "src/beadhive/adapters/impact_paths.py PACKAGE_TESTS",
        "add the test to PACKAGE_TESTS for each workspace package it imports, then "
        "uv run python scripts/root_composition_tests.py --validate-only",
        _package_tests_registered,
    ),
    Check(
        "Typer tree dump",
        "crates/beadhive/tests/fixtures/typer-tree.json",
        "uv run python scripts/render_typer_tree.py",
        _command("scripts/render_typer_tree.py", "--check"),
    ),
)


def _guarded(check: Check, root: Path) -> Outcome:
    try:
        return check.run(root)
    except Exception as exc:  # noqa: BLE001 - a crashed check is reported, never swallowed
        return Outcome(False, f"{type(exc).__name__}: {exc}")


def run_checks(
    checks: Sequence[Check] = CHECKS, root: Path = ROOT, *, workers: int = 4
) -> list[tuple[Check, Outcome]]:
    """Run every check concurrently; results keep the declared order."""
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        outcomes = list(pool.map(lambda check: _guarded(check, root), checks))
    return list(zip(checks, outcomes, strict=True))


def report(results: Sequence[tuple[Check, Outcome]], elapsed: float) -> int:
    stale = [(check, outcome) for check, outcome in results if not outcome.ok]
    for check, outcome in results:
        print(f"  {'✓' if outcome.ok else '✗'} {check.name}")
    if not stale:
        print(f"generated-evidence: OK ({len(results)} checks, {elapsed:.1f}s)")
        return 0
    print(f"generated-evidence: STALE ({len(stale)} of {len(results)} checks, {elapsed:.1f}s)")
    for check, outcome in stale:
        print(f"\n✗ {check.name} is not current: {check.artifact}")
        for line in outcome.detail.splitlines()[:20]:
            print(f"    {line}")
        print(f"  → re-run: {check.regenerate}")
    print("\nCommit the regenerated evidence and validate again.")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    del argv
    started = time.perf_counter()
    results = run_checks()
    return report(results, time.perf_counter() - started)


if __name__ == "__main__":
    raise SystemExit(main())
