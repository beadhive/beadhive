"""Inventory bh's runtime Python dependencies from the real manifests (bh-n0tooh spike).

Three sources, cross-checked:

1. **Declared**: ``[project].dependencies`` and every extra of the root ``pyproject.toml``,
   and of every ``packages/*/pyproject.toml``.
2. **Resolved**: the transitive closure of the root runtime set (and of each extra, as the
   packages it adds) in ``uv.lock``, following ``extra`` markers. Dev groups are excluded.
3. **Imported**: every absolute third-party import under ``src/`` and ``packages/*/src``
   (AST walk, stdlib and first-party roots removed), with the files that import it. This is
   how imports that are used but not declared show up.

    python3 inventory.py --out results/inventory.json
"""

from __future__ import annotations

import argparse
import ast
import collections
import json
import pathlib
import sys
import tomllib
import warnings

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[3]


def declared() -> dict:
    out = {}
    for path in [REPO / "pyproject.toml", *sorted(REPO.glob("packages/*/pyproject.toml"))]:
        project = tomllib.loads(path.read_text()).get("project", {})
        out[str(path.relative_to(REPO))] = {
            "name": project.get("name"),
            "dependencies": project.get("dependencies", []),
            "extras": project.get("optional-dependencies", {}),
            "scripts": project.get("scripts", {}),
            "entry_point_groups": sorted((project.get("entry-points") or {}).keys()),
        }
    return out


def resolved() -> dict:
    lock = tomllib.loads((REPO / "uv.lock").read_text())
    packages = {p["name"]: p for p in lock["package"]}

    def closure(seeds):
        seen, stack = {}, [(name, extras, ("beadhive",)) for name, extras in seeds]
        while stack:
            name, extras, path = stack.pop()
            if (name, extras) in seen:
                continue
            seen[(name, extras)] = path
            pkg = packages.get(name)
            if not pkg:
                continue
            deps = list(pkg.get("dependencies", []))
            for extra in extras or ():
                deps += pkg.get("optional-dependencies", {}).get(extra, [])
            for dep in deps:
                stack.append((dep["name"], tuple(dep.get("extra", ())) or None, path + (name,)))
        found = {}
        for (name, _), path in seen.items():
            found.setdefault(name, list(path))
        return found

    def seeds(deps):
        return [(d["name"], tuple(d.get("extra", ())) or None) for d in deps]

    root = packages["beadhive"]
    core = closure(seeds(root.get("dependencies", [])))
    extras = {}
    for extra, deps in root.get("optional-dependencies", {}).items():
        added = closure(seeds(deps))
        extras[extra] = sorted(set(added) - set(core))
    return {
        "core_count": len(core),
        "core": {
            name: {"version": packages[name]["version"], "via": via}
            for name, via in sorted(core.items())
            if name in packages
        },
        "extras_add": extras,
        "lock_packages": len(packages),
    }


def imported() -> dict:
    roots = [REPO / "src", *sorted((REPO / "packages").glob("*/src"))]
    first_party = {p.stem if p.is_file() else p.name for r in roots for p in r.iterdir()}
    std = set(sys.stdlib_module_names) | {"__future__"}
    hits: dict = collections.defaultdict(collections.Counter)
    for root in roots:
        for file in root.rglob("*.py"):
            try:
                with warnings.catch_warnings():  # a stray "\ " escape is not our concern here
                    warnings.simplefilter("ignore", SyntaxWarning)
                    tree = ast.parse(file.read_text())
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    if top not in std and top not in first_party:
                        hits[top][str(file.relative_to(REPO))] += 1
    return {
        top: {"files": len(files), "imports": sum(files.values()), "sites": sorted(files)}
        for top, files in sorted(hits.items())
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    result = {"declared": declared(), "resolved": resolved(), "imported": imported()}
    pathlib.Path(args.out).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    print(
        "core closure", result["resolved"]["core_count"], "of", result["resolved"]["lock_packages"]
    )
    for top, row in result["imported"].items():
        print(f"{top:22} {row['files']:4} files {row['imports']:4} imports")


if __name__ == "__main__":
    main()
