"""Keep root composition free of new inline ``bd`` argv routes."""

from __future__ import annotations

import ast
from functools import cached_property
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SOURCE = ROOT / "src" / "beadhive"

# These modules own host administration, bootstrap, repair, diagnostics, or a one-shot corpus
# migration.  Their reasons are documented in packages/beadhive-core/README.md; changing this
# allowlist is therefore an architecture decision rather than an incidental test update.
DIRECT_BD_ADMIN = frozenset(
    {
        "complexity_backfill.py",
        "doctor.py",
        "hive_repair.py",
        "hub.py",
        "onboard.py",
        "sync_remote.py",
    }
)

# Narrow exceptions inside otherwise application-facing modules.  The key is the enclosing
# function, so adding a second inline call elsewhere in either file still fails this check.
DIRECT_BD_ADMIN_SCOPES = {
    "backup.py": {
        # Backup administration's timeout-aware bd runner; callers supply backup-only commands.
        "_bd",
    },
    "cli.py": {
        # Explicit operator administration: export the current hive's complete corpus to the
        # configured backup mirror.  ``--all`` is backup policy, not an application route.
        "backup_export",
    },
    "hive_local_only.py": {
        # bh-sj2bf `bh hive replicate`: restore the beads remote onboard's push guard unset
        # (`bd config set sync.remote`), the inverse of onboard's own admin `config unset`.
        "restore_beads_remote",
        # ... and its rollback when a later publish/verify step fails (`config unset sync.remote`)
        "_unset_beads_remote",
    },
    "hq.py": {
        # HQ bootstrap/backup administration and its diagnostic version probe.
        "_bd",
        "_bd_version",
    },
    "store_bootstrap.py": {
        # Store bootstrap administration (bh-lniwf.4): the injectable runner that mints or clones
        # one partitioned store with `bd init`; process-cwd-pinned like onboard's own mint.
        "_default_runner",
    },
    "storage_migrate.py": {
        # One-shot storage administration needs status/config probes plus a deliberately unusual
        # process-cwd-pinned runner while moving a hive between embedded and server mode.
        "_issue_count",
        "_config_get_bool",
        "_bd",
        "verify_migration",
        "_effective_prefix",
    },
}

# Lower-level process boundaries that cannot import the root bd adapter without closing an import
# cycle, or deliberately own a scrubbed environment / long-lived process command.
RAW_BD_INFRASTRUCTURE = frozenset(
    {
        "dolt_health.py",
        "deps.py",
        "engine.py",
        "fleet.py",
        "hub.py",
        "onboard.py",
        "registry.py",
        "safety.py",
        "validate.py",
    }
)

RAW_BD_INFRASTRUCTURE_SCOPES = {
    "fence_data.py": {
        # The in-data fence adapter's ``bd sql`` runner sits below guard/host_adopt in the import
        # graph (the write guard consults it) while ``beadhive.bd`` imports ``beadhive.guard``;
        # routing through the bd adapter would close that cycle. Scoped to the one runner.
        "_bd",
    },
    # The runtime conformance kit (bh-m4vd5) drives a REAL scratch bd store with the standard
    # library only, so a third-party package can run it without beadhive's own bd routes (the
    # code under test).
    "runtime/conformance/bdhive.py": {"__init__", "_init_store", "bd"},
    "cli_root.py": {
        # Passthrough command-name vocabulary of the root callback (moved from cli.py, bh-lwz8a),
        # not a spawned argv; keeping it scoped prevents a new literal ``bd`` process command
        # elsewhere in the CLI root from inheriting an exemption.
        "_resolve_hive_routing_mode",
    },
}

# No root composition scope may use CliRoutes.forward/json_forward. Opaque terminal presentation
# is retained only through the named package routes ``presentation_show`` and
# ``presentation_list``, which constrain the operation while deliberately leaving its flags to bd.
GENERIC_FORWARD_SCOPES: dict[str, set[str]] = {}


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


class _Module:
    """One parsed module: its nodes, walked once, and the enclosing function of any of them.

    The three rules below share it, so the scan parses and walks each source file once."""

    def __init__(self, source: str, relative: str) -> None:
        self.relative = relative
        self.nodes: list[ast.AST] = [ast.parse(source, filename=relative)]
        for node in self.nodes:  # grows while iterating: the breadth-first order of ast.walk
            for value in vars(node).values():
                if isinstance(value, list):
                    self.nodes.extend(item for item in value if isinstance(item, ast.AST))
                elif isinstance(value, ast.AST):
                    self.nodes.append(value)

    @cached_property
    def _parents(self) -> dict[ast.AST, ast.AST]:
        return {child: parent for parent in self.nodes for child in ast.iter_child_nodes(parent)}

    def scope(self, node: ast.AST) -> str:
        """The name of the function enclosing ``node``."""
        while node in self._parents:
            node = self._parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node.name
        return "<module>"

    def finding(self, node: ast.expr, what: str) -> str:
        return f"{self.relative}:{node.lineno}: {what} in {self.scope(node)}"


def _bd_aliases(nodes: list[ast.AST]) -> tuple[set[str], set[str]]:
    """Module and callable names bound to ``beadhive.bd`` routes, including alias chains."""
    modules: set[str] = set()
    callables: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and node.module in {None, "beadhive"}:
            for imported in node.names:
                if imported.name == "bd":
                    modules.add(imported.asname or imported.name)
        elif isinstance(node, ast.ImportFrom) and node.module in {"bd", "beadhive.bd"}:
            for imported in node.names:
                if imported.name in {"run", "json"}:
                    callables.add(imported.asname or imported.name)
        elif isinstance(node, ast.Import):
            for imported in node.names:
                if imported.name == "beadhive.bd":
                    modules.add(imported.asname or imported.name)

    route_attributes = {f"{module}.{method}" for module in modules for method in ("run", "json")}
    if not route_attributes and not callables:
        return modules, callables  # no route is bound here, so no assignment can alias one
    assignments = [node for node in nodes if isinstance(node, (ast.Assign, ast.AnnAssign))]
    changed = True
    while changed:
        changed = False
        for assignment in assignments:
            value = assignment.value
            source = _dotted(value)
            if source not in route_attributes and source not in callables:
                continue
            targets = (
                assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
            )
            for target in targets:
                if isinstance(target, ast.Name) and target.id not in callables:
                    callables.add(target.id)
                    changed = True
    return modules, callables


def _direct_bd_calls(module: _Module) -> list[str]:
    modules, callables = _bd_aliases(module.nodes)
    routes = {f"{name}.{method}" for name in modules for method in ("run", "json")} | callables
    if not routes or module.relative in DIRECT_BD_ADMIN:
        return []
    allowed_scopes = DIRECT_BD_ADMIN_SCOPES.get(module.relative, set())
    return [
        module.finding(node, name)
        for node in module.nodes
        if isinstance(node, ast.Call)
        and (name := _dotted(node.func)) in routes
        and module.scope(node) not in allowed_scopes
    ]


def _raw_bd_argv(module: _Module) -> list[str]:
    if module.relative in RAW_BD_INFRASTRUCTURE:
        return []
    allowed_scopes = RAW_BD_INFRASTRUCTURE_SCOPES.get(module.relative, set())
    return [
        module.finding(node, "raw bd argv")
        for node in module.nodes
        if isinstance(node, (ast.List, ast.Tuple))
        and node.elts
        and isinstance(node.elts[0], ast.Constant)
        and node.elts[0].value == "bd"
        and module.scope(node) not in allowed_scopes
    ]


def _generic_forward_calls(module: _Module) -> list[str]:
    """Generic package forwarding would let arbitrary bd argv bypass named-route ownership."""
    allowed_scopes = GENERIC_FORWARD_SCOPES.get(module.relative, set())
    return [
        module.finding(node, node.func.attr)
        for node in module.nodes
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"forward", "json_forward"}
        and module.scope(node) not in allowed_scopes
    ]


def test_bd_module_import_aliases_cannot_hide_inline_routes() -> None:
    source = (
        "from . import bd as bd_mod\n"
        "import beadhive.bd\n\n"
        "def application():\n"
        "    bd_mod.run([\"ready\"], '.')\n"
        "    beadhive.bd.json([\"list\"], '.')\n"
    )
    assert _direct_bd_calls(_Module(source, "application.py")) == [
        "application.py:5: bd_mod.run in application",
        "application.py:6: beadhive.bd.json in application",
    ]


def test_bd_callable_and_assignment_aliases_cannot_hide_inline_routes() -> None:
    source = (
        "from .bd import run as invoke\n"
        "from . import bd as bd_mod\n"
        "assigned = bd_mod.json\n"
        "chained = assigned\n\n"
        "def application():\n"
        "    invoke([\"ready\"], '.')\n"
        "    chained([\"list\"], '.')\n"
    )
    assert _direct_bd_calls(_Module(source, "application.py")) == [
        "application.py:7: invoke in application",
        "application.py:8: chained in application",
    ]


def test_cli_raw_bd_literal_exception_is_function_scoped() -> None:
    source = 'def application():\n    command = ["bd", "ready"]\n'
    assert _raw_bd_argv(_Module(source, "cli_root.py")) == [
        "cli_root.py:2: raw bd argv in application"
    ]
    vocabulary = 'def _resolve_hive_routing_mode():\n    names = ("bd", "git")\n'
    assert _raw_bd_argv(_Module(vocabulary, "cli_root.py")) == []


def test_generic_package_forwarders_cannot_hide_arbitrary_routes() -> None:
    source = (
        "def application(routes, args):\n"
        "    routes.forward(args)\n"
        "    routes.json_forward(['ready'])\n"
    )
    assert _generic_forward_calls(_Module(source, "application.py")) == [
        "application.py:2: forward in application",
        "application.py:3: json_forward in application",
    ]


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_root_bd_argv_is_package_routed_or_an_explicit_admin_boundary() -> None:
    direct: list[str] = []
    raw: list[str] = []
    generic: list[str] = []
    for path in sorted(SOURCE.rglob("*.py")):
        module = _Module(path.read_text(), path.relative_to(SOURCE).as_posix())
        direct.extend(_direct_bd_calls(module))
        raw.extend(_raw_bd_argv(module))
        generic.extend(_generic_forward_calls(module))

    assert direct == [], "inline bd adapter calls must move to beadhive-bd-cli:\n" + "\n".join(
        direct
    )
    assert raw == [], (
        "raw bd argv must move to beadhive-bd-cli or be documented infra:\n" + "\n".join(raw)
    )
    assert generic == [], (
        "generic bd forwarding must become a named beadhive-bd-cli route:\n" + "\n".join(generic)
    )
