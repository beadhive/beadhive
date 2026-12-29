"""Native path-rule impact backend.

Each attest key's ``paths`` selector is a newline-separated list of fnmatch patterns.  Matching
paths invalidate that key.  A path matching no key remains unowned so the shared fail-closed
policy expands the answer to every key.
"""

from __future__ import annotations

import fnmatch
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from ..modules.work.domain.impact import BackendImpact, ImpactRequest

PATHS_BACKEND = "paths"
PATHS_BACKEND_VERSION = "1"
ROOT_COMPOSITION = "@root-composition"

# Registered root tests for every workspace distribution consumed by the root project.  The
# paths live here, beside the derived dependency resolver, so impact analysis can fail closed
# before declaring a package change resolved when its root test closure is unknown.
PACKAGE_TESTS: dict[str, tuple[str, ...]] = {
    # Root's bd StoreLoader (bh-b8aur), `bh backfill` and the complexity pass wiring (bh-xxmb1),
    # the timeline verb and `export --history` (bh-yk67l) compose all three BeadLog libraries.
    "beadhive-backfill": (
        "tests/test_backfill_bd.py",
        "tests/test_backfill_bd_int.py",
        "tests/test_backfill_cli.py",
        "tests/test_backfill_cli_int.py",
        "tests/test_backfill_commit_linkage.py",
        "tests/test_backfill_continuous.py",
        "tests/test_backfill_coverage_advisory.py",
        "tests/test_backfill_coverage_cli.py",
        "tests/test_backfill_create.py",
        "tests/test_backfill_decide_cli.py",
        "tests/test_backfill_decide_select_cli.py",
        "tests/test_backfill_gapfill_created.py",
        "tests/test_backfill_history_cli.py",
        "tests/test_backfill_history_config.py",
        "tests/test_backfill_history_trials_int.py",
        "tests/test_backfill_reconcile_docs.py",
        "tests/test_backfill_source_passes_cli.py",
        "tests/test_backfill_source_passes_int.py",
        "tests/test_backfill_store_cli.py",
        "tests/test_backfill_store_xtdb_int.py",
        "tests/test_backfill_timeline_cli.py",
        "tests/test_backfill_verdicts_cli.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_complexity_backfill.py",
        "tests/test_hive_ready.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_work_merge_backfill.py",
    ),
    # The XTDB BeadLog store plugin (bh-qjrj9): the `beadlog.store` composition root, its
    # status/doctor CLI, `bh backfill apply|export --store`, the manifest drift and import
    # isolation guards, and the integration-marked load into a real XTDB.
    "beadhive-beadlog-xtdb": (
        "tests/contracts/test_beadlog_xtdb_manifest_drift.py",
        "tests/contracts/test_builtin_plugin_manifests.py",
        "tests/test_backfill_store_cli.py",
        "tests/test_backfill_store_xtdb_int.py",
        "tests/test_beadlog_store_import_isolation.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_source_compiles_clean.py",
        "tests/unit/bootstrap/test_beadlog_store_composition.py",
        "tests/unit/bootstrap/test_beadlog_xtdb_plugin_cli.py",
    ),
    "beadhive-bd-cli": (
        "tests/test_bd_cli.py",
        "tests/test_bd_cli_boundary.py",
        "tests/test_bd_cli_lazy_imports.py",
        "tests/test_beads_routing.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_gate_lookup.py",
        "tests/test_gate_lookup_int.py",
        "tests/test_github_checkpoint_repro_int.py",
        "tests/test_guard_primary.py",
        "tests/test_intake_api_store.py",
        "tests/test_intake_api_store_real_service.py",
        "tests/test_intake_bead_store.py",
        "tests/test_intake_bead_store_int.py",
        "tests/test_intake_dimension_reset_int.py",
        "tests/test_intake_hold_int.py",
        "tests/test_intake_investigate_int.py",
        "tests/test_intake_link_int.py",
        "tests/test_intake_milestones_int.py",
        "tests/test_merge_slot.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_swarm_list.py",
        "tests/test_swarm_list_int.py",
        "tests/test_unread_gates.py",
        "tests/test_work_show_read_ahead.py",
    ),
    # The optional Gas City runtime (bh-1kvun): root never imports it; these root tests pin its
    # import-boundary class and its root-workspace-check wiring.
    "beadhive-gascity": (
        "tests/test_check_declared_dependencies.py",
        "tests/test_check_package_imports.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_workspace_native_gate.py",
    ),
    "beadhive-beads-client": (
        "tests/harness/bd_serve.py",  # the conformance bd_hive's disposable bd serve (bh-1q9kbi)
        "tests/test_bd_read_wake_int.py",  # the bd read wake path (bh-h4a82k.8)
        "tests/test_bd_session_reads.py",
        "tests/test_bd_session_reads_real_service.py",
        "tests/test_bd_session_writes.py",  # the api-ready shell writes over the session
        "tests/test_beads_command_sessions.py",
        "tests/test_beads_routing.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_dispatch_state.py",
        "tests/test_engine.py",  # the bd serve supervisor's auto-push override (bh-0j84u0)
        "tests/test_intake_api_store.py",
        "tests/test_intake_api_store_real_service.py",
        "tests/test_lease_api.py",  # lease heartbeat and reclaim over the API
        "tests/test_plan.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_work_lifecycle_shell.py",
        "tests/test_work_queue.py",
        "tests/test_work_reads.py",
        "tests/test_work_review_shell.py",
        "tests/test_work_review_route.py",
    ),
    "beadhive-core": (
        "tests/test_beads_command_sessions.py",
        "tests/test_beads_routing.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_claim_fence.py",
        "tests/test_contributor_payload.py",  # the publication gate text's classification
        "tests/test_dispatch_state.py",
        "tests/test_gate_lookup.py",
        "tests/test_lease_api.py",  # DISPATCH_CAPABILITIES for the lease API seam
        "tests/test_source_compiles_clean.py",
        "tests/test_unread_gates.py",
        "tests/test_work_assignment_boundaries.py",
        "tests/test_work_lifecycle_shell.py",
        "tests/test_work_queue.py",
        "tests/test_work_reads.py",
        "tests/test_work_review_shell.py",
        "tests/test_work_review_route.py",
    ),
    # Root tests that compose the HQ storage port (bh-wnhkn scaffold; bh-xxkf7.7 registration).
    "beadhive-hq-storage": (
        "tests/test_check_declared_dependencies.py",
        "tests/test_director_failover.py",
        "tests/test_epoch_fencing_protocol.py",
        "tests/test_failover_observer.py",
        "tests/test_failover_policy.py",
        "tests/test_failover_reclaim.py",
        "tests/test_failover_reclaim_protocol.py",
        "tests/test_fake_clock.py",
        "tests/test_fence_audit.py",
        "tests/test_fence_composed_int.py",
        "tests/test_fence_cutover.py",
        "tests/test_fence_data.py",
        "tests/test_fence_data_int.py",
        "tests/test_fence_orphan.py",
        "tests/test_fence_orphan_int.py",
        "tests/test_hive_forward.py",
        "tests/test_host_adopt_coexistence.py",
        "tests/test_hq_sql_config_port.py",
        "tests/test_hq_sql_placement.py",
        "tests/test_sender_stall_protocol.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_writer_adopt.py",
        "tests/test_writer_adopt_int.py",
    ),
    "beadhive-hq-storage-dolt": (
        "tests/test_check_declared_dependencies.py",
        "tests/test_failover_reclaim.py",
        "tests/test_fence_audit.py",
        "tests/test_fence_composed_int.py",
        "tests/test_fence_data.py",
        "tests/test_fence_data_int.py",
        "tests/test_fence_guard_shapes_int.py",
        "tests/test_fence_orphan_int.py",
        "tests/test_hq_release_catalog_int.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_writer_adopt_int.py",
    ),
    # The stdlib-only plugin SDK (bh-yogyfo): the wire codec the product host shares, the port
    # description and the plugin server, held to the recorded fixtures through the real host.
    "beadhive-plugin-sdk": (
        # A fixture module, not a test: it imports this package, so root composition
        # requires every direct importer to be registered.
        "tests/fixtures/plugin_sdk/worktree_native_plugin.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_plugin_conformance.py",
        "tests/test_plugin_process_host.py",
        "tests/test_plugin_sdk_host.py",
        "tests/test_plugin_wire_schemas.py",
        "tests/test_source_compiles_clean.py",
    ),
    "beadhive-plugins": (
        "tests/test_build_verify_surfaces.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_contributor.py",
        "tests/test_contributor_publish_gate_int.py",
        "tests/test_github_projection.py",
        "tests/test_plugin_conformance.py",
        "tests/test_plugin_process_host.py",
        "tests/test_plugin_sdk_host.py",
        "tests/test_plugin_wire_schemas.py",
        "tests/test_plugins.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_startup_gc.py",
        "tests/test_two_store_e2e_int.py",
    ),
    # Root tests that adapt today's host slots to the validation broker port (bh-uljpc), select
    # the broker engine (bh-qrixp), resolve per-key reservations (bh-9oc32), set up a run
    # inside its execution root (bh-mf1o4) and run a gate's keys side by side (bh-qhrl6), submit's
    # included (bh-dub6mf), and show what a waiting key needs and who holds the grants (bh-1473w0).
    # The GitHub tracker adapter plugin (bh-h8kab, bh-51fdo): the real built-in manifest, the lazy
    # provider row and the known-adapter table against the packaged manifest.
    "beadhive-tracker-github": (
        "tests/test_check_declared_dependencies.py",
        "tests/test_config_store_binding.py",
        "tests/test_source_compiles_clean.py",
        "tests/unit/bootstrap/test_tracker_github_composition.py",
        "tests/unit/bootstrap/test_tracker_github_label_prune.py",
    ),
    "beadhive-validation-broker": (
        "tests/test_check_declared_dependencies.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_validation_broker_engine.py",
        "tests/test_validation_broker_queue.py",
        "tests/test_validation_broker_slots.py",
        "tests/test_validation_key_runner.py",
        "tests/test_validation_recipe_signals.py",  # bh-s0j7va
        "tests/test_validation_recipes.py",
        "tests/test_validation_reservations.py",
        "tests/test_validation_routed_gate.py",
        "tests/test_validation_run_root.py",
        "tests/test_validation_side_by_side.py",
        "tests/test_validation_side_by_side_gate.py",
        "tests/test_validation_submit_side_by_side.py",
    ),
    "beadhive-worktrees": (
        # A fixture module, not a test: it imports this package, so root composition
        # requires every direct importer to be registered.
        "tests/fixtures/plugin_sdk/worktree_native_plugin.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_plugin_conformance.py",
        "tests/test_plugin_process_host.py",
        "tests/test_plugin_sdk_host.py",
        "tests/test_plugin_wire_schemas.py",
        "tests/test_removal_discard.py",
        "tests/test_retire.py",
        "tests/test_source_compiles_clean.py",
        "tests/test_worktree.py",
        "tests/test_worktree_inventory_boundaries.py",
        "tests/unit/integrations/test_herdr_binding_conformance.py",
    ),
    "beadlog": (
        "tests/test_backfill_bd.py",
        "tests/test_backfill_bd_int.py",
        "tests/test_backfill_cli.py",
        "tests/test_backfill_cli_int.py",
        "tests/test_backfill_commit_linkage.py",
        "tests/test_backfill_continuous.py",
        "tests/test_backfill_coverage_advisory.py",
        "tests/test_backfill_coverage_cli.py",
        "tests/test_backfill_create.py",
        "tests/test_backfill_decide_cli.py",
        "tests/test_backfill_decide_select_cli.py",
        "tests/test_backfill_gapfill_created.py",
        "tests/test_backfill_history_cli.py",
        "tests/test_backfill_history_config.py",
        "tests/test_backfill_history_trials_int.py",
        "tests/test_backfill_reconcile_docs.py",
        "tests/test_backfill_source_passes_cli.py",
        "tests/test_backfill_source_passes_int.py",
        "tests/test_backfill_store_cli.py",
        "tests/test_backfill_store_xtdb_int.py",
        "tests/test_backfill_timeline_cli.py",
        "tests/test_backfill_verdicts_cli.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_complexity_backfill.py",
        "tests/test_source_compiles_clean.py",
    ),
    "beadlog-sources": (
        "tests/test_backfill_bd.py",
        "tests/test_backfill_bd_int.py",
        "tests/test_backfill_cli.py",
        "tests/test_backfill_cli_int.py",
        "tests/test_backfill_commit_linkage.py",
        "tests/test_backfill_continuous.py",
        "tests/test_backfill_coverage_advisory.py",
        "tests/test_backfill_coverage_cli.py",
        "tests/test_backfill_create.py",
        "tests/test_backfill_decide_cli.py",
        "tests/test_backfill_decide_select_cli.py",
        "tests/test_backfill_gapfill_created.py",
        "tests/test_backfill_history_cli.py",
        "tests/test_backfill_history_config.py",
        "tests/test_backfill_history_trials_int.py",
        "tests/test_backfill_ledgers.py",
        "tests/test_backfill_reconcile_docs.py",
        "tests/test_backfill_source_passes_cli.py",
        "tests/test_backfill_source_passes_int.py",
        "tests/test_backfill_store_cli.py",
        "tests/test_backfill_store_xtdb_int.py",
        "tests/test_backfill_timeline_cli.py",
        "tests/test_backfill_verdicts_cli.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_complexity_backfill.py",
        # The wire 2.39.0 bh-plugin/1 payload artifacts promote its evidence and judge schemas.
        "tests/test_plugin_conformance.py",
        "tests/test_plugin_process_host.py",
        "tests/test_plugin_wire_schemas.py",
        "tests/test_source_compiles_clean.py",
    ),
    # The XTDB loader library (dev/CI group only): root reaches it only through the opt-in plugin
    # (bh-qjrj9), so its root closure is the plugin's store CLI and the real-XTDB load.
    "beadlog-xtdb": (
        "tests/test_backfill_store_cli.py",
        "tests/test_backfill_store_xtdb_int.py",
        "tests/test_check_declared_dependencies.py",
        "tests/test_source_compiles_clean.py",
    ),
}


class UnresolvedRootComposition(ValueError):
    """A root workspace dependency has no registered root-test closure."""


def _dependency_group_requirements(groups: Mapping[str, Any]) -> tuple[str, ...]:
    """Expand every PEP 735 dependency group, including nested group references."""
    requirements: list[str] = []

    def visit(name: str, ancestors: tuple[str, ...] = ()) -> None:
        if name in ancestors:
            cycle = " -> ".join((*ancestors, name))
            raise UnresolvedRootComposition(f"cyclic dependency-group include: {cycle}")
        entries = groups.get(name, ())
        if not isinstance(entries, list):
            raise UnresolvedRootComposition(f"dependency-group {name!r} must be a list")
        for entry in entries:
            if isinstance(entry, str):
                requirements.append(entry)
                continue
            if isinstance(entry, dict) and isinstance(entry.get("include-group"), str):
                visit(entry["include-group"], (*ancestors, name))
                continue
            raise UnresolvedRootComposition(
                f"dependency-group {name!r} has an unsupported entry: {entry!r}"
            )

    for group_name in groups:
        visit(group_name)
    return tuple(requirements)


def _wheel_package_roots(payload: Mapping[str, Any]) -> tuple[Path, ...]:
    wheel = (
        (payload.get("tool") or {})
        .get("hatch", {})
        .get("build", {})
        .get("targets", {})
        .get("wheel", {})
    )
    packages: Iterable[Any] = wheel.get("packages", ())
    return tuple(Path(package) for package in packages if isinstance(package, str))


def selector_patterns(selector: str | None) -> tuple[str, ...]:
    """Parse one path selector, ignoring blank lines and comments."""
    return tuple(
        line
        for raw in (selector or "").splitlines()
        if (line := raw.strip()) and not line.startswith("#")
    )


def matches_path(path: str, pattern: str) -> bool:
    """Match repository-relative paths with the same fnmatch semantics used by policy config."""
    return fnmatch.fnmatchcase(path, pattern)


def root_composition_package_patterns(repo: str | Path) -> tuple[str, ...]:
    """Derive package paths whose public surfaces are composed by the root project."""
    root = Path(repo)
    payload = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = payload.get("project") or {}
    requirements = [
        *project.get("dependencies", ()),
        *(
            requirement
            for group in (project.get("optional-dependencies") or {}).values()
            for requirement in group
        ),
        *_dependency_group_requirements(payload.get("dependency-groups") or {}),
    ]
    dependency_names = {
        canonicalize_name(Requirement(requirement).name) for requirement in requirements
    }
    members = (payload.get("tool") or {}).get("uv", {}).get("workspace", {}).get("members", ())
    wheel_roots = _wheel_package_roots(payload)
    patterns: list[str] = []
    unresolved: list[str] = []
    for member_glob in members:
        for directory in sorted(root.glob(member_glob)):
            manifest = directory / "pyproject.toml"
            if not manifest.is_file():
                continue
            package = tomllib.loads(manifest.read_text(encoding="utf-8"))
            name = str((package.get("project") or {}).get("name") or "")
            canonical_name = canonicalize_name(name)
            member_root = directory.relative_to(root)
            vendored = any(package_root.is_relative_to(member_root) for package_root in wheel_roots)
            if name and (canonical_name in dependency_names or vendored):
                if canonical_name not in PACKAGE_TESTS:
                    unresolved.append(canonical_name)
                patterns.append(f"{directory.relative_to(root).as_posix()}/*")
    if unresolved:
        raise UnresolvedRootComposition(
            "root workspace dependencies lack PACKAGE_TESTS mappings: "
            + ", ".join(sorted(set(unresolved)))
        )
    return tuple(sorted(set(patterns)))


def expanded_selector_patterns(repo: str | Path, selector: str | None) -> tuple[str, ...]:
    """Expand derived selector tokens while leaving ordinary fnmatch rules unchanged."""
    expanded: list[str] = []
    for pattern in selector_patterns(selector):
        if pattern == ROOT_COMPOSITION:
            expanded.extend(root_composition_package_patterns(repo))
        else:
            expanded.append(pattern)
    return tuple(dict.fromkeys(expanded))


class PathsImpactBackend:
    """Resolve key impact from configured repository-relative path patterns."""

    name = PATHS_BACKEND
    version = PATHS_BACKEND_VERSION

    def analyze(self, request: ImpactRequest) -> BackendImpact:
        key_units: dict[str, tuple[str, ...]] = {}
        owners: dict[str, list[str]] = {change.path: [] for change in request.changed}

        for key in request.keys:
            patterns = expanded_selector_patterns(request.repo, key.selector(self.name))
            units = tuple(f"{key.name}:{pattern}" for pattern in patterns)
            key_units[key.name] = units
            for change in request.changed:
                owners[change.path].extend(
                    unit
                    for pattern, unit in zip(patterns, units, strict=True)
                    if matches_path(change.path, pattern)
                )

        affected = frozenset(unit for units in owners.values() for unit in units)
        return BackendImpact(
            backend_version=self.version,
            owners={path: tuple(sorted(set(units))) for path, units in owners.items()},
            affected_units=affected,
            key_units=key_units,
            proven_keys=frozenset(name for name, units in key_units.items() if units),
        )


__all__ = [
    "PATHS_BACKEND",
    "PATHS_BACKEND_VERSION",
    "PACKAGE_TESTS",
    "ROOT_COMPOSITION",
    "UnresolvedRootComposition",
    "PathsImpactBackend",
    "expanded_selector_patterns",
    "matches_path",
    "root_composition_package_patterns",
    "selector_patterns",
]
