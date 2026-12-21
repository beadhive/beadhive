#!/usr/bin/env python3
"""The one-way ratchet on legacy ``beadhive.config`` / ``beadhive.config_schema`` dependencies.

The ledger (``docs/design/config-consumer-migration-ledger.json``) guards the migration off the
legacy config facades onto the config module's consumer port: it records the extraction
baseline, the removal prerequisites, and CEILINGS - the files allowed to import either facade
and, per test file, the most config patch points it may hold. ``--check`` measures the checkout
live (AST) and fails when any file exceeds its ceiling: a new importer, or a new patch point.
Fewer is always allowed.

Nothing volatile is committed (bh-j926ql): no line numbers, no live counts. Schema 3 recorded
every patch point by line and had to equal a fresh render byte for byte, so any change that
shifted lines in a patching test file staled every concurrent landing. A ceiling moves only by
a deliberate commit: the default run TIGHTENS (drops headroom, never raises); ``--admit``
records the live measurement, raising a ceiling, as a reviewed change.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER = ROOT / "docs/design/config-consumer-migration-ledger.json"
SCHEMA_VERSION = 4

#: ``ceilings`` key -> (source directory, facade module name). Each is a sorted path list.
IMPORTER_LISTS = {
    "production_config_importers": ("src/beadhive", "config"),
    "production_config_schema_importers": ("src/beadhive", "config_schema"),
    "test_config_importers": ("tests", "config"),
    "test_config_schema_importers": ("tests", "config_schema"),
}
#: ``ceilings`` key -> ``{test path: most patch points}``.
PATCH_POINTS = "config_patch_points"
ADMIT_HINT = (
    "read config through beadhive.config_consumer_ports (production) or a CapabilitySettings "
    "fixture (tests); raising a ceiling is a reviewed change: "
    "uv run python scripts/config_dependency_ledger.py --admit"
)


def _imports_name(tree: ast.AST, name: str) -> bool:
    absolute = f"beadhive.{name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name == absolute or alias.name.startswith(f"{absolute}.") for alias in node.names
        ):
            return True
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.module == "beadhive" and any(alias.name == name for alias in node.names):
            return True
        if node.module == absolute or (node.level and node.module == name):
            return True
        if node.level and node.module is None and any(alias.name == name for alias in node.names):
            return True
    return False


def _python_files(directory: Path) -> list[Path]:
    return sorted(path for path in directory.rglob("*.py") if "__pycache__" not in path.parts)


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"))


def _importers(root: Path, directory: str, name: str) -> list[str]:
    return [
        path.relative_to(root).as_posix()
        for path in _python_files(root / directory)
        if _imports_name(_parse(path), name)
    ]


def _string_constants(call: ast.Call) -> list[tuple[int, str]]:
    values = []
    for node in (*call.args, *(keyword.value for keyword in call.keywords)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            values.append((node.lineno, node.value))
    return values


def _module_name(root: Path, path: Path) -> str:
    relative = path.relative_to(root / "src").with_suffix("")
    parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
    return ".".join(parts)


def _adapter_aliases(root: Path = ROOT) -> dict[str, dict[str, str]]:
    """Map production ``module.attribute`` seams to their dynamic facade target."""
    routes: dict[str, dict[str, str]] = {}
    for path in _python_files(root / "src/beadhive"):
        aliases: dict[str, str] = {}
        for node in ast.walk(_parse(path)):
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.module != "config_consumer_ports" and node.module != (
                "beadhive.config_consumer_ports"
            ):
                continue
            for alias in node.names:
                aliases[alias.asname or alias.name] = "beadhive.config"
        if aliases:
            routes[_module_name(root, path)] = aliases
    return routes


def _beadhive_module_imports(tree: ast.AST) -> dict[str, str]:
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("beadhive."):
                    imports[alias.asname or alias.name] = alias.name
        elif (
            isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("beadhive")
        ):
            for alias in node.names:
                imports[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return imports


def _attribute_parts(node: ast.AST) -> tuple[str, ...] | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return tuple(reversed(parts))


def _resolve_imported_expression(node: ast.AST, module_imports: dict[str, str]) -> str | None:
    parts = _attribute_parts(node)
    if parts is None:
        return None
    for length in range(len(parts), 0, -1):
        prefix = ".".join(parts[:length])
        imported = module_imports.get(prefix)
        if imported is not None:
            suffix = ".".join(parts[length:])
            return f"{imported}.{suffix}" if suffix else imported
    return None


def _indirect_adapter_patch(
    receiver: ast.AST,
    attribute: str,
    module_imports: dict[str, str],
    adapter_aliases: dict[str, dict[str, str]],
) -> tuple[str, str] | None:
    resolved = _resolve_imported_expression(receiver, module_imports)
    if resolved is None or "." not in resolved:
        return None
    module, adapter_attribute = resolved.rsplit(".", 1)
    facade = adapter_aliases.get(module, {}).get(adapter_attribute)
    if facade is None:
        return None
    return f"{module}.{adapter_attribute}.{attribute}", f"{facade}.{attribute}"


def source_patch_points(
    tree: ast.AST, adapter_aliases: dict[str, dict[str, str]]
) -> set[tuple[int, str, str, str]]:
    """Every config patch point in one parsed test file, as ``(line, target, facade, kind)``.

    The line only tells two identical patches apart; it is never committed.
    """
    points: set[tuple[int, str, str, str]] = set()
    module_imports = _beadhive_module_imports(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for line, value in _string_constants(node):
            if value == "beadhive.config" or value.startswith("beadhive.config."):
                points.add((line, value, value, "string-facade"))
        if not (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "setattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            continue
        attribute = node.args[1].value
        receiver = node.args[0]
        if isinstance(receiver, ast.Name) and receiver.id in {
            "config",
            "config_mod",
            "cfg_mod",
            "_config",
        }:
            target = f"beadhive.config.{attribute}"
            points.add((node.lineno, target, target, "direct-facade"))
            continue
        indirect = _indirect_adapter_patch(receiver, attribute, module_imports, adapter_aliases)
        if indirect is not None:
            target, facade_target = indirect
            points.add((node.lineno, target, facade_target, "indirect-adapter"))
    return points


def _patch_point_counts(root: Path) -> dict[str, int]:
    adapter_aliases = _adapter_aliases(root)
    counts = {}
    for path in _python_files(root / "tests"):
        count = len(source_patch_points(_parse(path), adapter_aliases))
        if count:
            counts[path.relative_to(root).as_posix()] = count
    return counts


def measure(root: Path = ROOT) -> dict[str, Any]:
    """The live dependencies of ``root``, shaped like the ledger's ``ceilings``."""
    measured: dict[str, Any] = {
        key: _importers(root, directory, name) for key, (directory, name) in IMPORTER_LISTS.items()
    }
    measured[PATCH_POINTS] = _patch_point_counts(root)
    return measured


def violations(live: dict[str, Any], ceilings: dict[str, Any]) -> list[str]:
    """Every live dependency above its ceiling, phrased as the file that grew. Lower is fine."""
    errors = []
    for key, (_directory, name) in IMPORTER_LISTS.items():
        allowed = set(ceilings.get(key) or ())
        errors.extend(
            f"{path}: new beadhive.{name} importer, not in ceilings.{key}"
            for path in live[key]
            if path not in allowed
        )
    limits = ceilings.get(PATCH_POINTS) or {}
    errors.extend(
        f"{path}: {count} config patch points exceed its ceiling {limits.get(path, 0)} "
        f"(ceilings.{PATCH_POINTS})"
        for path, count in sorted(live[PATCH_POINTS].items())
        if count > limits.get(path, 0)
    )
    return errors


def tighten(ceilings: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    """Lower every ceiling to the live measurement; never raise one."""
    tightened: dict[str, Any] = {
        key: sorted(set(ceilings.get(key) or ()) & set(live[key])) for key in IMPORTER_LISTS
    }
    limits = ceilings.get(PATCH_POINTS) or {}
    tightened[PATCH_POINTS] = {
        path: min(limit, live[PATCH_POINTS][path])
        for path, limit in sorted(limits.items())
        if live[PATCH_POINTS].get(path, 0) > 0
    }
    return tightened


def build_ledger(ceilings: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "purpose": (
            "One-way ratchet on the legacy beadhive.config and beadhive.config_schema facades: "
            "the files allowed to import them and, per test file, the most config patch points "
            "it may hold. scripts/config_dependency_ledger.py --check measures the checkout live "
            "and fails when a file exceeds its ceiling; fewer is always allowed. No line numbers "
            "or live counts are committed (bh-j926ql)."
        ),
        "baseline": {
            "revision": "5e47c61107a67a26676fc5890a89f0fd0b715c78",
            "production_config_importers": 95,
            "test_config_importers": 135,
            "historical_test_blast_radius": 129,
            "production_config_schema_importers": 8,
        },
        "ceilings": {
            **{key: sorted(ceilings.get(key) or ()) for key in IMPORTER_LISTS},
            PATCH_POINTS: dict(sorted((ceilings.get(PATCH_POINTS) or {}).items())),
        },
        "remaining_broad_dependencies": {
            "paths": "every path in ceilings.production_config_importers",
            "owner": "bh-18hud.5 compatibility migration ledger",
            "rationale": (
                "retained legacy capability outside the work/telemetry/plugin migration "
                "batch; removal requires a separately bounded port and its reverse-"
                "dependent compatibility closure"
            ),
        },
        "compatibility": {
            "facades_retained": ["beadhive.config", "beadhive.config_schema"],
            "successor_contracts": "beadhive.modules.config.contracts",
            "consumer_port": (
                "beadhive.modules.config.application.consumer_settings.CapabilitySettings"
            ),
            "legacy_adapter": "beadhive.config_consumer_ports",
        },
        "removal_prerequisites": [
            "live production_config_importers contains only the approved outward legacy adapter",
            "live production_config_schema_importers is empty",
            (
                "live config_patch_points is empty or every remaining point has an approved "
                "replacement contract"
            ),
            (
                "CLI, MCP, YAML, environment, schema, facade, and integration compatibility "
                "closures are green"
            ),
            "a separate reviewed compatibility change authorizes facade removal",
        ],
        "selective_ci_graduation_claimed": False,
    }


def _render(ledger: dict[str, Any]) -> str:
    return json.dumps(ledger, indent=2, sort_keys=True) + "\n"


def summary(live: dict[str, Any], ceilings: dict[str, Any]) -> str:
    """``live/ceiling`` per ceiling: the current counts, which the ledger never commits."""
    parts = [f"{key} {len(live[key])}/{len(ceilings.get(key) or ())}" for key in IMPORTER_LISTS]
    patch_live = sum(live[PATCH_POINTS].values())
    patch_ceiling = sum((ceilings.get(PATCH_POINTS) or {}).values())
    parts.append(f"{PATCH_POINTS} {patch_live}/{patch_ceiling}")
    return ", ".join(parts)


def check(text: str, live: dict[str, Any]) -> list[str]:
    """Why the checked ledger ``text`` fails the ratchet against ``live``, or ``[]``."""
    ceilings = json.loads(text).get("ceilings") or {}
    errors = violations(live, ceilings)
    if errors:
        errors.append(f"-> {ADMIT_HINT}")
    if text != _render(build_ledger(ceilings)):
        errors.append(
            "not the canonical rendering of its ceilings; run "
            "uv run python scripts/config_dependency_ledger.py (tightens, never raises)"
        )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="fail when a file exceeds its ceiling")
    mode.add_argument(
        "--admit",
        action="store_true",
        help="record the live measurement as the ceilings (raises them: a reviewed change)",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_LEDGER)
    args = parser.parse_args()
    live = measure()
    text = args.output.read_text(encoding="utf-8") if args.output.exists() else None
    if args.check:
        if text is None:
            print(f"config dependency ledger: missing {args.output}")
            return 1
        errors = check(text, live)
        if errors:
            print(f"config dependency ledger: ratchet failed ({args.output})")
            print("\n".join(errors))
            return 1
        ceilings = json.loads(text)["ceilings"]
        print(f"config dependency ledger: OK, live/ceiling: {summary(live, ceilings)}")
        return 0
    if args.admit or text is None:
        ceilings = live
    else:
        ceilings = tighten(json.loads(text).get("ceilings") or {}, live)
    args.output.write_text(_render(build_ledger(ceilings)), encoding="utf-8")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
