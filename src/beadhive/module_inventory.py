"""Deterministic module inventory and the path-to-module lookup (Rust ADR A14, item 6).

One generated document lists every module of the repository: its id, kind, owned path globs,
public interface (names only), allowed dependencies, impact key and port status.  It is just
enough tracking to follow the port and to map a bead's ``path:`` labels to modules.  It carries
no footprints, lanes or sequencers.

Sources, all read from the tracked tree so the output never depends on the host:

* ``packages/*/pyproject.toml`` and ``plugin.json`` (package class, workspace dependencies);
* the ``src/beadhive/{modules,kernel,adapters,integrations,bootstrap}`` layout;
* ``docs/design/import-boundary-exceptions.toml`` (ledger entry ids per importing module);
* ``crates/*/Cargo.toml`` (crates, bins, workspace path dependencies).

Ownership is by directory glob, so a new file that adds no module, import package, consumer
import path or ledger entry (or a new flat-root directory or layer-level file) does not change
the document.  Every tracked ``.py`` / ``.rs`` file
under ``src/``, ``packages/`` and ``crates/`` maps to exactly one module: ``build_inventory``
raises ``InventoryError`` on any unowned or ambiguous path, so the drift check enforces it
(``unowned_paths`` and ``ambiguous_paths`` name the offenders).  Cargo manifests are read for
plain, renamed (``package =``) and ``[target.*.dependencies]`` workspace path dependencies and
for declared, ``src/main.rs`` and ``src/bin/`` binaries; feature-gated or generated targets are
left to the cargo-metadata check (A14 item 3).
"""

from __future__ import annotations

import ast
import json
import re
import tomllib
import warnings
from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any

__all__ = [
    "FORMAT_VERSION",
    "KINDS",
    "PORT_STATUSES",
    "InventoryError",
    "ambiguous_paths",
    "build_inventory",
    "glob_matches",
    "module_for_path",
    "render",
    "unowned_paths",
]

FORMAT_VERSION = 1


class InventoryError(ValueError):
    """The tracked tree cannot be mapped totally and uniquely onto modules."""


#: A14 item 6 kinds, plus ``flat-root`` for the one module that owns the unbounded flat root.
KINDS = (
    "package-library",
    "package-plugin",
    "capability",
    "kernel",
    "adapter",
    "integration",
    "bootstrap",
    "crate",
    "flat-root",
)
PORT_STATUSES = ("python", "modularizing", "porting", "rust")
#: Hand-set port status by module id.  Everything else is ``python`` (``rust`` for a crate).
PORT_STATUS_OVERRIDES: Mapping[str, str] = {}

ROOT_FLAT_ID = "root-flat"
SRC = "src/beadhive"
#: Layer directory under ``src/beadhive`` -> (module kind, id prefix).
LAYERS: Mapping[str, tuple[str, str]] = {
    "modules": ("capability", "modules"),
    "kernel": ("kernel", "kernel"),
    "adapters": ("adapter", "adapters"),
    "integrations": ("integration", "integrations"),
}
BOOTSTRAP_ID = "bootstrap"
#: The package template is listed and owned, but never a dependency target.
TEMPLATE_PACKAGE = "packages/_template"
#: Impact key per package name; every other package is owned by ``packages``.  Documentation only,
#: not the selection set: it names the module's primary attest key, while the evaluated selector
#: lives in config.
PACKAGE_IMPACT_KEYS: Mapping[str, str] = {
    "beadhive-bd-cli": "bd-cli",
    "beadhive-hq-storage": "hq-storage",
    "beadhive-hq-storage-dolt": "hq-storage",
    "beadhive-pants": "root-composition",
    "beadhive-gascity": "root-composition",
    "beadhive-tracker-github": "root-composition",
    "beadhive-beadlog-xtdb": "root-composition",
}
ROOT_IMPACT_KEY = "unit"
CRATE_IMPACT_KEY = "rust"
#: Boundary rules (modular-dependency ADR, Decision 1): a leaf capability imports no other
#: capability's contracts, and a capability may be barred from specific others.
LEAF_CAPABILITIES = frozenset({"tracker"})
CAPABILITY_EXCLUSIONS: Mapping[str, frozenset[str]] = {"intake": frozenset({"work", "planning"})}

_SOURCE_SUFFIXES = (".py", ".rs")
_SOURCE_ROOTS = ("src/", "packages/", "crates/")


# --- globs -------------------------------------------------------------------------------


@cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def glob_matches(pattern: str, path: str) -> bool:
    """``**`` spans directories, ``*`` stays inside one path segment; patterns are anchored."""
    return _glob_regex(pattern).match(path) is not None


def _modules_of(inventory: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> Sequence[Any]:
    return inventory["modules"] if isinstance(inventory, Mapping) else inventory


def _owners(path: str, modules: Sequence[Mapping[str, Any]]) -> list[str]:
    return [
        module["id"]
        for module in modules
        if any(glob_matches(glob, path) for glob in module["owned_paths"])
    ]


def module_for_path(
    path: str, inventory: Mapping[str, Any] | Sequence[Mapping[str, Any]]
) -> str | None:
    """Return the id of the one module owning repo-relative ``path``, or None if unowned.

    ``inventory`` is the loaded document or its ``modules`` list.  A path owned by more than
    one module is an inventory defect and raises ``InventoryError`` (a ``ValueError``).
    """
    owners = _owners(path.removeprefix("./"), _modules_of(inventory))
    if len(owners) > 1:
        raise InventoryError(f"{path} is owned by several modules: {', '.join(sorted(owners))}")
    return owners[0] if owners else None


def _in_scope(tracked: Iterable[str]) -> list[str]:
    return sorted(
        path
        for path in tracked
        if path.startswith(_SOURCE_ROOTS) and path.endswith(_SOURCE_SUFFIXES)
    )


def unowned_paths(tracked: Iterable[str], inventory: Mapping[str, Any]) -> list[str]:
    """Tracked ``.py`` / ``.rs`` files under src/, packages/ and crates/ no module owns."""
    return [p for p in _in_scope(tracked) if not _owners(p, inventory["modules"])]


def ambiguous_paths(tracked: Iterable[str], inventory: Mapping[str, Any]) -> list[str]:
    """The same files, when more than one module owns them."""
    return [p for p in _in_scope(tracked) if len(_owners(p, inventory["modules"])) > 1]


# --- discovery ---------------------------------------------------------------------------


def _children(tracked: Sequence[str], prefix: str) -> dict[str, bool]:
    """Direct children of ``prefix`` (ending in '/') among tracked paths; True when a directory."""
    found: dict[str, bool] = {}
    for path in tracked:
        if not path.startswith(prefix):
            continue
        head, sep, _ = path[len(prefix) :].partition("/")
        found[head] = found.get(head, False) or bool(sep)
    return found


def _norm_dep(requirement: str) -> str:
    name = re.split(r"[\s<>=!~;\[(]", requirement.strip(), maxsplit=1)[0]
    return name.lower().replace("_", "-")


def _read_toml(root: Path, rel: str) -> dict[str, Any]:
    return tomllib.loads((root / rel).read_text(encoding="utf-8"))


def _module(
    module_id: str,
    kind: str,
    owned: list[str],
    interface: Iterable[str],
    deps: Iterable[str],
    impact: str,
) -> dict[str, Any]:
    default = "rust" if kind == "crate" else "python"
    return {
        "id": module_id,
        "kind": kind,
        "owned_paths": sorted(owned),
        "public_interface": sorted(set(interface)),
        "allowed_dependencies": sorted(set(deps) - {module_id}),
        "impact_key": impact,
        "port_status": PORT_STATUS_OVERRIDES.get(module_id, default),
        "ledger_entries": [],
    }


def _root_layers(tracked: Sequence[str]) -> list[dict[str, Any]]:
    modules: list[dict[str, Any]] = []
    for layer, (kind, prefix) in LAYERS.items():
        base = f"{SRC}/{layer}/"
        for name, is_dir in sorted(_children(tracked, base).items()):
            stem = name if is_dir else name.removesuffix(".py")
            if (not is_dir and not name.endswith(".py")) or stem.startswith("_"):
                continue
            owned = [f"{base}{name}/**"] if is_dir else [f"{base}{name}"]
            interface = [f"beadhive.{layer}.{stem}"]
            sub = f"{base}{stem}/contracts"
            has_contracts = any(
                p.startswith((sub + "/", f"{base}{stem}/contracts.py")) for p in tracked
            )
            if kind == "capability":
                interface = [f"beadhive.{layer}.{stem}.contracts"] if has_contracts else []
            elif kind == "kernel" and has_contracts:
                interface.append(f"beadhive.{layer}.{stem}.contracts")
            module_id = f"{prefix}/{stem}"
            if any(m["id"] == module_id for m in modules):
                raise InventoryError(
                    f"duplicate module id {module_id!r}: {base}{stem}.py and {base}{stem}/"
                )
            modules.append(_module(module_id, kind, owned, interface, (), ROOT_IMPACT_KEY))
    if any(p.startswith(f"{SRC}/bootstrap/") for p in tracked):
        modules.append(
            _module(
                BOOTSTRAP_ID,
                "bootstrap",
                [f"{SRC}/bootstrap/**"],
                ["beadhive.bootstrap"],
                (),
                ROOT_IMPACT_KEY,
            )
        )
    return modules


def _root_flat(tracked: Sequence[str], claimed: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The flat root: direct files of src/beadhive, plus every unclaimed directory beneath it."""
    owned = [f"{SRC}/*"]
    for name, is_dir in sorted(_children(tracked, f"{SRC}/").items()):
        if is_dir and name not in LAYERS and name != "bootstrap":
            owned.append(f"{SRC}/{name}/**")
    for layer in LAYERS:  # layer entries that are not themselves a module (``__init__``, ``_x/``)
        base = f"{SRC}/{layer}/"
        for n, is_dir in sorted(_children(tracked, base).items()):
            probe = f"{base}{n}/x" if is_dir else f"{base}{n}"
            if not any(glob_matches(g, probe) for m in claimed for g in m["owned_paths"]):
                owned.append(f"{base}{n}/**" if is_dir else f"{base}{n}")
    return _module(ROOT_FLAT_ID, "flat-root", owned, [], (), ROOT_IMPACT_KEY)


def _plugin_marker(tracked: Sequence[str], pkg: str) -> bool:
    return any(
        p.startswith(f"{pkg}/src/") and p.endswith("/plugin.json") and p.count("/") == 4
        for p in tracked
    )


def _packages(root: Path, tracked: Sequence[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    modules: list[dict[str, Any]] = []
    info: dict[str, Any] = {}
    for name in sorted(n for n, d in _children(tracked, "packages/").items() if d):
        pkg = f"packages/{name}"
        if f"{pkg}/pyproject.toml" not in tracked:
            continue
        project = _read_toml(root, f"{pkg}/pyproject.toml").get("project", {})
        groups = project.get("entry-points", {})
        is_plugin = _plugin_marker(tracked, pkg) or bool(groups.get("beadhive.runtimes"))
        import_names = sorted(
            n
            for n, d in _children(tracked, f"{pkg}/src/").items()
            if d and f"{pkg}/src/{n}/__init__.py" in tracked
        )
        dist = str(project.get("name", name))
        info[pkg] = {
            "dist": _norm_dep(dist),
            "plugin": is_plugin,
            "import_names": import_names,
            "requires": [_norm_dep(r) for r in project.get("dependencies", [])],
        }
        modules.append(
            _module(
                pkg,
                "package-plugin" if is_plugin else "package-library",
                [f"{pkg}/**"],
                import_names,
                (),
                PACKAGE_IMPACT_KEYS.get(name, "packages"),
            )
        )
    return modules, info


def _crates(root: Path, tracked: Sequence[str]) -> list[dict[str, Any]]:
    modules: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    manifests: dict[str, dict[str, Any]] = {}
    for name in sorted(n for n, d in _children(tracked, "crates/").items() if d):
        rel = f"crates/{name}/Cargo.toml"
        if rel not in tracked:
            continue
        manifests[name] = _read_toml(root, rel)
        names[manifests[name].get("package", {}).get("name", name)] = f"crates/{name}"
    for name, manifest in manifests.items():
        deps: set[str] = set()
        tables = [manifest]
        tables += [t for t in manifest.get("target", {}).values() if isinstance(t, dict)]
        for scope in tables:
            for table_name in ("dependencies", "build-dependencies", "dev-dependencies"):
                for dep, spec in scope.get(table_name, {}).items():
                    if not isinstance(spec, dict) or not ("path" in spec or spec.get("workspace")):
                        continue
                    target = spec.get("package", dep)  # a renamed dependency names its package
                    if target in names:
                        deps.add(names[target])
        declared = [b for b in manifest.get("bin", []) if "name" in b]
        bin_names = {b["name"] for b in declared}
        crate = f"crates/{name}/"
        if manifest.get("package", {}).get("autobins", True):  # auto-discovered binaries
            if f"{crate}src/main.rs" in tracked and not any(
                b.get("path") == "src/main.rs" for b in declared
            ):
                bin_names.add(manifest.get("package", {}).get("name", name))
            bin_names |= {
                p[len(crate + "src/bin/") :].split("/", 1)[0].removesuffix(".rs")
                for p in tracked
                if p.startswith(crate + "src/bin/") and p.endswith(".rs")
            }
        bins = [f"bin:{b}" for b in bin_names]
        modules.append(
            _module(f"crates/{name}", "crate", [f"crates/{name}/**"], bins, deps, CRATE_IMPACT_KEY)
        )
    return modules


# --- interfaces and dependencies ---------------------------------------------------------


def _imported_modules(source: str) -> set[str]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a scanned file's bad escape is not our warning
            tree = ast.parse(source)
    except SyntaxError:
        return set()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
            if node.module == "beadhive":  # ``from beadhive import x`` names ``beadhive.x``
                found.update(
                    f"beadhive.{alias.name}"
                    for alias in node.names
                    if alias.name != "*" and not alias.name.startswith("_")
                )
    return found


def _add_package_consumers(
    root: Path, tracked: Sequence[str], modules: list[dict[str, Any]], info: Mapping[str, Any]
) -> None:
    """Extend each package's interface with the import paths other modules use."""
    owner_of = {n: pkg for pkg, meta in info.items() for n in meta["import_names"]}
    used: dict[str, set[str]] = {pkg: set() for pkg in info}
    used[ROOT_FLAT_ID] = set()
    tracked_set = set(tracked)
    for path in tracked:
        if not path.endswith(".py") or "/tests/" in path:
            continue
        in_root = path.startswith(f"{SRC}/")
        pkg_self = path.split("/", 2)[:2]
        in_pkg = path.startswith("packages/") and "/src/" in path
        if not (in_root or in_pkg):
            continue
        self_pkg = "/".join(pkg_self) if in_pkg else None
        try:
            source = (root / path).read_text(encoding="utf-8")
        except FileNotFoundError:  # tracked but deleted in the working tree
            continue
        if not any(name in source for name in owner_of) and not (in_pkg and "beadhive" in source):
            continue  # cheap prefilter: parsing every root file dominates the run
        for dotted in _imported_modules(source):
            top = dotted.split(".", 1)[0]
            if in_pkg and top == "beadhive":
                flat = _flat_root_import(dotted, tracked_set, modules)
                if flat is not None:
                    used[ROOT_FLAT_ID].add(flat)
                continue
            pkg = owner_of.get(top)
            if pkg is None or pkg == self_pkg:
                continue
            if any(part.startswith("_") for part in dotted.split(".")):
                continue
            used[pkg].add(dotted)
    for module in modules:
        if module["id"] in used:
            module["public_interface"] = sorted(
                set(module["public_interface"]) | used[module["id"]]
            )


def _flat_root_import(
    dotted: str, tracked: set[str], modules: Sequence[Mapping[str, Any]]
) -> str | None:
    """The public dotted path of a ``beadhive.*`` import when the flat root owns its file."""
    parts = dotted.split(".")
    if any(part.startswith("_") for part in parts):
        return None
    for end in range(len(parts), 1, -1):
        stem = f"{SRC}/{'/'.join(parts[1:end])}"
        for candidate in (f"{stem}.py", f"{stem}/__init__.py"):
            if candidate in tracked:
                if _owners(candidate, modules) == [ROOT_FLAT_ID]:
                    return ".".join(parts[:end])
                return None
    return None


def _assign_dependencies(modules: list[dict[str, Any]], info: Mapping[str, Any]) -> None:
    by_id = {m["id"]: m for m in modules}
    caps = [m["id"] for m in modules if m["kind"] == "capability"]
    kernels = [m["id"] for m in modules if m["kind"] == "kernel"]
    layered = [m["id"] for m in modules if m["kind"] in {"adapter", "integration"}]
    libraries = [
        m["id"] for m in modules if m["kind"] == "package-library" and m["id"] != TEMPLATE_PACKAGE
    ]
    dist_to_id = {meta["dist"]: pkg for pkg, meta in info.items()}
    for module in modules:
        mid, kind = module["id"], module["kind"]
        deps: list[str]
        if kind == "capability":
            leaf = mid.split("/", 1)[1] in LEAF_CAPABILITIES
            barred = CAPABILITY_EXCLUSIONS.get(mid.split("/", 1)[1], frozenset())
            deps = kernels + libraries
            if not leaf:
                deps += [c for c in caps if c.split("/", 1)[1] not in barred]
        elif kind == "kernel":
            deps = kernels + caps + libraries
        elif kind in {"adapter", "integration"}:
            deps = kernels + caps + libraries
        elif kind == "bootstrap":
            deps = kernels + caps + layered + libraries
        elif kind == "flat-root":
            deps = [
                i
                for i in by_id
                if i != ROOT_FLAT_ID
                and i != TEMPLATE_PACKAGE
                and by_id[i]["kind"] != "package-plugin"
            ]
        elif kind in {"package-library", "package-plugin"}:
            meta = info[mid]
            deps = [dist_to_id[r] for r in meta["requires"] if r in dist_to_id]
            if kind == "package-plugin" and "beadhive" in meta["requires"]:
                deps += caps + kernels + [ROOT_FLAT_ID]
        else:
            continue  # crates already carry their Cargo path dependencies
        module["allowed_dependencies"] = sorted(set(deps) - {mid})


def _attach_ledger(root: Path, modules: list[dict[str, Any]]) -> None:
    ledger = root / "docs" / "design" / "import-boundary-exceptions.toml"
    if not ledger.is_file():
        return
    data = tomllib.loads(ledger.read_text(encoding="utf-8"))
    for section in ("boundary_exception", "cycle_exception", "facade"):
        for entry in data.get(section, []):
            path = entry.get("importer_path") or entry.get("facade_path")
            owner = module_for_path(path, modules) if path else None
            if owner is not None:
                next(m for m in modules if m["id"] == owner)["ledger_entries"].append(entry["id"])
    for module in modules:
        module["ledger_entries"] = sorted(module["ledger_entries"])


def build_inventory(root: Path, tracked: Sequence[str]) -> dict[str, Any]:
    """Build the inventory document from the tracked files under ``root``."""
    tracked = sorted(set(tracked))
    layered = _root_layers(tracked)
    packages, info = _packages(root, tracked)
    modules = [*layered, *packages, *_crates(root, tracked)]
    modules.append(_root_flat(tracked, modules))
    _assign_dependencies(modules, info)
    _add_package_consumers(root, tracked, modules, info)
    modules.sort(key=lambda m: m["id"])
    _attach_ledger(root, modules)
    document = {"format_version": FORMAT_VERSION, "modules": modules}
    unowned, ambiguous = unowned_paths(tracked, document), ambiguous_paths(tracked, document)
    if unowned or ambiguous:
        raise InventoryError(
            "the inventory is not total: "
            f"unowned {unowned[:10]!r}{'...' if len(unowned) > 10 else ''}, "
            f"ambiguous {ambiguous[:10]!r}{'...' if len(ambiguous) > 10 else ''}"
        )
    return document


def render(document: Mapping[str, Any]) -> str:
    """The checked-in byte form: sorted keys, two-space indent, trailing newline."""
    return json.dumps(document, indent=2, sort_keys=True) + "\n"
