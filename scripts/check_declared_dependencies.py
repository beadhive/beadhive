"""Fail when a third-party module imported by shipped code is not declared by its distribution.

Every top-level module imported (statically, anywhere in the file, including lazy and
``TYPE_CHECKING`` imports) under ``src/beadhive`` or ``packages/*/src`` must be one of:

- the standard library;
- first-party: shipped by the same distribution, or another in-repo workspace distribution
  (cross-distribution rules belong to ``check_package_imports.py``);
- provided by a distribution the owning ``pyproject.toml`` declares, in ``[project].dependencies``
  or any ``[project.optional-dependencies]`` extra (lazy imports behind an extra are legitimate).

The root distribution also vendors the import packages in ``[tool.hatch.build.targets.wheel]``, so
those source trees are checked against the root declaration, not their own. A module that resolves
only through another dependency's graph (bh-g999e7: PyYAML, platformdirs, mcp, pydantic,
pydantic_core) fails here until it is declared.

Import name -> distribution comes from the installed environment (``packages_distributions``), with
a normalised-name fallback for declared distributions that are not installed. Run through
``uv run`` so the project environment is the one inspected. A tool like deptry was considered and
not adopted: it analyses one project at a time and has no notion of a wheel that vendors sibling
workspace source trees, which is the root distribution's shape here.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
import warnings
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Import names whose distribution name differs and that may be absent from the environment.
_KNOWN_IMPORT_NAMES: dict[str, str] = {
    "yaml": "pyyaml",
    "ruamel": "ruamel-yaml",
    "jwt": "pyjwt",
    "attr": "attrs",
    "attrs": "attrs",
    "dateutil": "python-dateutil",
    "markdown_it": "markdown-it-py",
}

# Marker module name for a file that cannot be parsed: reported, never skipped (fail closed).
_UNPARSEABLE = "<unparseable>"

# Namespace import packages with no single owning distribution (not in the environment unless the
# extra is installed). Kept explicit: a prefix match would let `pydantic-settings` declare
# `pydantic`.
_NAMESPACE_PACKAGES: frozenset[str] = frozenset({"opentelemetry"})

# Conformance suites ship test tooling inside runtime packages on purpose: they are imported only by
# a plugin author's own test run (docs/spikes/bh-n0tooh-dependency-inventory.md, "Test code shipped
# in runtime packages"). Entries are (path suffix, module); nothing else may import them undeclared.
_TEST_SUPPORT_ALLOWED: frozenset[tuple[str, str]] = frozenset(
    (path, module)
    for path in (
        "beadhive_hq_storage/contract.py",
        "beadhive_validation_broker/contract.py",
        "beadhive/runtime/conformance/suite.py",
    )
    for module in ("pytest", "hypothesis")
)

# First-party fallbacks that exist only as hook-copy names, never installed from an index, scoped
# to the one file that imports them: (path suffix, module).
_IGNORED_MODULES: frozenset[tuple[str, str]] = frozenset(
    {
        ("beadhive/hq_authority_guard.py", "beadyard_identity"),
        ("beadhive/hq_authority_guard.py", "manifest_guard"),
    }
)


@dataclass(frozen=True, order=True)
class Violation:
    path: str
    line: int
    module: str
    owner: str

    def render(self) -> str:
        if self.module == _UNPARSEABLE:
            return f"{self.path}:{self.line}: file cannot be parsed, so its imports are unchecked"
        return (
            f"{self.path}:{self.line}: third-party module {self.module!r} is imported but not "
            f"declared by {self.owner}"
        )


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _req_name(requirement: str) -> str:
    return _norm(re.split(r"[\s<>=!~;\[(@]", requirement.strip(), maxsplit=1)[0])


def declared_distributions(pyproject: dict, *, extras_only: bool = False) -> set[str]:
    project = pyproject.get("project", {})
    names = set() if extras_only else {_req_name(r) for r in project.get("dependencies", [])}
    for extra in project.get("optional-dependencies", {}).values():
        names.update(_req_name(r) for r in extra)
    return names


def _import_to_dists() -> dict[str, set[str]]:
    return {
        mod: {_norm(d) for d in dists} for mod, dists in metadata.packages_distributions().items()
    }


def imported_modules(path: Path) -> list[tuple[str, int]]:
    """Top-level absolute module names imported anywhere in one file, with line numbers."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # old escape sequences in shipped sources
            tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [(_UNPARSEABLE, exc.lineno or 1)]
    except UnicodeDecodeError:
        return [(_UNPARSEABLE, 1)]
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((a.name.split(".")[0], node.lineno) for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.module.split(".")[0], node.lineno))
    return found


def _top_levels(src: Path) -> set[str]:
    if not src.is_dir():
        return set()
    return {p.name.removesuffix(".py") for p in src.iterdir() if p.is_dir() or p.suffix == ".py"}


def _py_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def check(root: Path = ROOT) -> list[Violation]:
    stdlib = set(sys.stdlib_module_names)
    import_to_dists = _import_to_dists()
    root_pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))

    # (owner label, declared dists, source dirs to scan, first-party names shipped together)
    units: list[tuple[str, set[str], list[Path]]] = []
    root_declared = declared_distributions(root_pyproject)
    wheel = (
        root_pyproject.get("tool", {})
        .get("hatch", {})
        .get("build", {})
        .get("targets", {})
        .get("wheel", {})
        .get("packages", [])
    )
    # A vendored tree is declared by the root wheel, or by an optional extra of its own source
    # distribution (e.g. beadlog-sources[md]): that is the opt-in the lazy import is probing for.
    for entry in wheel:
        extras: set[str] = set()
        parts = Path(entry).parts
        if parts[0] == "packages" and (root / "packages" / parts[1] / "pyproject.toml").is_file():
            own = tomllib.loads(
                (root / "packages" / parts[1] / "pyproject.toml").read_text(encoding="utf-8")
            )
            extras = declared_distributions(own, extras_only=True)
        units.append(("beadhive (root wheel)", root_declared | extras, [root / entry]))
    vendored = {Path(p).parts[1] for p in wheel if p.startswith("packages/")}
    for pkg in sorted((root / "packages").glob("*/")):
        pyproject_path = pkg / "pyproject.toml"
        if not pyproject_path.is_file() or pkg.name in vendored or not (pkg / "src").is_dir():
            continue
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        units.append(
            (
                data.get("project", {}).get("name", pkg.name),
                declared_distributions(data),
                [pkg / "src"],
            )
        )

    first_party: set[str] = set()
    for pkg_src in [root / "src", *sorted((root / "packages").glob("*/src"))]:
        first_party |= _top_levels(pkg_src)

    violations: set[Violation] = set()
    for owner, declared, dirs in units:
        for directory in dirs:
            for file in _py_files(directory) if directory.is_dir() else []:
                for module, line in imported_modules(file):
                    rel = file.relative_to(root).as_posix()
                    if module == _UNPARSEABLE:
                        violations.add(Violation(rel, line, module, owner))
                        continue
                    if module in stdlib or module in first_party:
                        continue
                    if any(rel.endswith(p) and module == m for p, m in _IGNORED_MODULES):
                        continue
                    if any(rel.endswith(p) and module == m for p, m in _TEST_SUPPORT_ALLOWED):
                        continue
                    dists = set(import_to_dists.get(module, set()))
                    dists.add(_norm(_KNOWN_IMPORT_NAMES.get(module, module)))
                    if dists & declared:
                        continue
                    # Namespace packages are provided by several `<ns>-*` distributions.
                    if module in _NAMESPACE_PACKAGES and any(
                        d.startswith(f"{module}-") for d in declared
                    ):
                        continue
                    violations.add(Violation(str(file.relative_to(root)), line, module, owner))
    return sorted(violations)


def main() -> int:
    violations = check()
    for violation in violations:
        print(violation.render(), file=sys.stderr)
    if violations:
        modules = sorted({v.module for v in violations})
        print(
            f"check_declared_dependencies: {len(violations)} undeclared import(s) "
            f"({', '.join(modules)}); declare them in the owning pyproject.toml",
            file=sys.stderr,
        )
        return 1
    print("check_declared_dependencies: every imported third-party module is declared")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
