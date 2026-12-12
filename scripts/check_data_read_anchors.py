"""Static backstop of the data-read guard (bh-063kta; S2 verdict condition 3).

The runtime guard (``tests/harness/data_read_guard.py``) sees reads through ``sys.addaudithook``,
which is blind to ``stat``-family calls (``exists``, ``is_file``), to reads served from an
in-process cache and to file I/O inside C or Rust extensions. This stdlib-AST check closes part of
that gap: a test module under ``tests/`` that anchors on the repository root and declares no
``reads_repo`` marker fails with the anchor's line.

A root anchor is any of, in a ``test_*.py`` / ``*_test.py`` module outside ``tests/fixtures``:

- a ``Path(__file__)`` / ``os.path.dirname(__file__)`` chain (``.parent``, ``.parents[n]``,
  ``dirname``; ``resolve()``/``absolute()``/``abspath``/``realpath`` are transparent) that
  reaches the repository root or above it;
- ``.rootpath`` / ``.rootdir`` (pytest's root);
- ``<module>.__file__`` of an imported repository module (``from beadhive import engine`` then
  ``Path(engine.__file__)``; ``import beadhive.engine``; ``importlib.import_module("...")``): a
  module under ``src/`` or ``packages/*/src`` always sits inside the checkout, so any chain from
  it reads repository data (bh-7puk9q);
- a name imported from a non-test module under ``tests/`` (``harness/**``,
  ``stateful_fixtures.py``, ...) whose module-level value is such a chain.

Not detected (the runtime guard is the only net for these): a module bound from
``importlib.import_module`` to a variable, a name rebound after import, ``sys.modules[...]``
lookups, ``inspect.getfile``, ``__spec__.origin`` and ``importlib.resources``.

An anchor whose every use joins constant segments into ``tests/fixtures/...`` does not fire (the
data-read guard exempts fixtures too), and neither does a ``Path(__file__).parent / "fixtures"``
anchor that stays inside ``tests/``. The granularity is the module: any ``reads_repo`` marker in
it (module ``pytestmark``, a class or function decorator, or a ``reads_repo_fixture``) satisfies
the check; the runtime guard checks each test.

``tests/data_read_anchor_allowlist.toml`` exempts modules: ``[[allow]]`` entries with a reason,
and ``[pending]`` ``modules`` (plus any ``[pending.<name>]`` sub-table's), the unmarked
root-anchoring modules that predate the guard, which the declaration beads drain. An entry whose
module no longer has an undeclared anchor is stale and fails, so both lists only shrink.
"""

from __future__ import annotations

import argparse
import ast
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = Path("tests") / "data_read_anchor_allowlist.toml"
_TRANSPARENT_METHODS = {"resolve", "absolute", "expanduser"}
_TRANSPARENT_FUNCS = {"abspath", "realpath", "normpath", "Path", "PurePath", "PosixPath", "str"}
_ROOT_ATTRS = {"rootpath", "rootdir"}
_NEEDLES = ("__file__", *sorted(_ROOT_ATTRS))


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    what: str

    def render(self) -> str:
        return (
            f"{self.path}:{self.line}: anchors on the repository root ({self.what}) without a "
            "reads_repo marker; declare @pytest.mark.reads_repo(paths=[...]) (a module "
            "pytestmark for import-time reads) or stay inside tests/ "
            f"(data-read guard static backstop; exemptions in {ALLOWLIST.as_posix()})"
        )


def _func_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _level(node: ast.AST, files: frozenset[ast.AST] = frozenset()) -> int | None:
    """How many directories above ``__file__`` the expression reaches (0: the file itself).

    ``files`` holds the ``<repo module>.__file__`` attribute nodes, which count as ``__file__``.
    """
    if isinstance(node, ast.Name) and node.id == "__file__":
        return 0
    if node in files:
        return 0
    if isinstance(node, ast.Attribute):
        if node.attr == "parent":
            base = _level(node.value, files)
            return None if base is None else base + 1
        return None
    if isinstance(node, ast.Subscript):
        if (
            isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, int)
        ):
            base = _level(node.value.value, files)
            return None if base is None else base + node.slice.value + 1
        return None
    if isinstance(node, ast.Call):
        name = _func_name(node.func)
        if isinstance(node.func, ast.Attribute) and name in _TRANSPARENT_METHODS:
            return _level(node.func.value, files)
        if name == "dirname" and len(node.args) == 1:
            base = _level(node.args[0], files)
            return None if base is None else base + 1
        if name in _TRANSPARENT_FUNCS and len(node.args) == 1:
            return _level(node.args[0], files)
    return None


class _Index:
    """One pass over a module: parent links, name loads, anchor seeds, imports, declarations."""

    def __init__(self, tree: ast.AST) -> None:
        self.parents: dict[ast.AST, ast.AST] = {}
        self.loads: dict[str, list[ast.Name]] = {}
        self.seeds: list[ast.AST] = []
        self.imports: list[ast.ImportFrom] = []
        self.bindings: dict[str, str] = {}  # local name -> dotted module it was imported as
        self.file_attrs: list[ast.Attribute] = []  # every `<expr>.__file__`
        self.declares = False
        stack = [tree]
        while stack:
            node = stack.pop()
            for child in ast.iter_child_nodes(node):
                self.parents[child] = node
                stack.append(child)
            if isinstance(node, ast.Name):
                if node.id == "__file__":
                    self.seeds.append(node)
                elif isinstance(node.ctx, ast.Load):
                    self.loads.setdefault(node.id, []).append(node)
                if node.id == "reads_repo_fixture":
                    self.declares = True
            elif isinstance(node, ast.Attribute):
                if node.attr == "__file__":
                    self.file_attrs.append(node)
                if node.attr in _ROOT_ATTRS:
                    self.seeds.append(node)
                elif node.attr in ("reads_repo", "reads_repo_fixture"):
                    self.declares = True
            elif isinstance(node, ast.ImportFrom):
                self.imports.append(node)
                if not node.level and node.module:
                    for alias in node.names:
                        self.bindings[alias.asname or alias.name] = f"{node.module}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.bindings[alias.asname] = alias.name
                    else:
                        top = alias.name.split(".")[0]
                        self.bindings[top] = top


def _dotted(node: ast.AST, bindings: dict[str, str]) -> str | None:
    """The dotted module an expression names: an imported name, an attribute chain off one, or
    ``importlib.import_module("<constant>")``."""
    if isinstance(node, ast.Name):
        return bindings.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value, bindings)
        return None if base is None else f"{base}.{node.attr}"
    if (
        isinstance(node, ast.Call)
        and _func_name(node.func) in {"import_module", "__import__"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return node.args[0].value
    return None


def _source_roots(root: Path) -> list[Path]:
    return [root / "src", *sorted(root.glob("packages/*/src"))]


def _is_repo_module(root: Path, dotted: str) -> bool:
    """The dotted name is a module (or package) whose source is in this checkout's ``src`` trees."""
    parts = dotted.split(".")
    for base in _source_roots(root):
        if base.joinpath(*parts).with_suffix(".py").is_file():
            return True
        if base.joinpath(*parts, "__init__.py").is_file():
            return True
    return False


def _repo_file_attrs(index: _Index, root: Path | None) -> list[ast.Attribute]:
    """``<repo module>.__file__`` nodes: the base resolves to a module under a source tree."""
    if root is None:
        return []
    out = []
    for node in index.file_attrs:
        dotted = _dotted(node.value, index.bindings)
        if dotted is not None and _is_repo_module(root, dotted):
            out.append(node)
    return out


def _joins(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> tuple[list[str], ast.AST]:
    """Constant path segments joined onto ``node``; returns them and the outermost join."""
    segments: list[str] = []
    while True:
        parent = parents.get(node)
        if (
            isinstance(parent, ast.BinOp)
            and isinstance(parent.op, ast.Div)
            and parent.left is node
            and isinstance(parent.right, ast.Constant)
            and isinstance(parent.right.value, str)
        ):
            segments += [s for s in parent.right.value.split("/") if s]
            node = parent
            continue
        call = parents.get(parent) if parent is not None else None
        if (
            isinstance(parent, ast.Attribute)
            and parent.attr == "joinpath"
            and parent.value is node
            and isinstance(call, ast.Call)
            and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in call.args)
        ):
            for a in call.args:
                segments += [s for s in a.value.split("/") if s]  # type: ignore[union-attr]
            node = call
            continue
        if (
            isinstance(parent, ast.Call)
            and _func_name(parent.func) == "join"
            and parent.args
            and parent.args[0] is node
            and all(
                isinstance(a, ast.Constant) and isinstance(a.value, str) for a in parent.args[1:]
            )
        ):
            for a in parent.args[1:]:
                segments += [s for s in a.value.split("/") if s]  # type: ignore[union-attr]
            node = parent
            continue
        return segments, node


def _is_fixture(prefix: list[str], segments: list[str]) -> bool:
    full = prefix + segments
    return full[:2] == ["tests", "fixtures"]


def _assigned_name(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str | None:
    parent = parents.get(node)
    if isinstance(parent, ast.Assign) and parent.value is node and len(parent.targets) == 1:
        target = parent.targets[0]
        if isinstance(target, ast.Name):
            return target.id
    if isinstance(parent, ast.AnnAssign) and parent.value is node:
        if isinstance(parent.target, ast.Name):
            return parent.target.id
    return None


def _uses_only_fixtures(index: _Index, name: str, prefix: list[str], depth: int = 0) -> bool:
    """Every load of ``name`` joins into ``tests/fixtures`` (directly or through another name)."""
    loads = index.loads.get(name, ())
    if depth > 4 or not loads:
        return False  # an unused anchor still anchors (the backstop is coarse on purpose)
    for node in loads:
        segments, outer = _joins(node, index.parents)
        if _is_fixture(prefix, segments):
            continue
        sub = _assigned_name(outer, index.parents)
        if (
            sub is not None
            and sub != name
            and _uses_only_fixtures(index, sub, prefix + segments, depth + 1)
        ):
            continue
        return False
    return True


def _anchors(
    rel: str, index: _Index, *, by_use: bool = True, root: Path | None = None
) -> list[tuple[int, str, str | None, list[str]]]:
    """Root anchors in one module: (line, description, assigned name, constant prefix).

    ``by_use`` drops a named anchor whose every use joins into ``tests/fixtures``. ``root``
    enables the ``<repo module>.__file__`` anchors, which need the checkout to resolve imports.
    """
    depth = len(Path(rel).parts)
    module_files = _repo_file_attrs(index, root)
    files = frozenset(module_files)
    out = []
    for seed in [*index.seeds, *module_files]:
        is_module = seed in files
        if isinstance(seed, ast.Attribute) and not is_module:
            node: ast.AST = seed
            level, what = depth, f".{seed.attr}"
        else:
            node, level = seed, 0
            while True:  # climb to the outermost link of the __file__ chain
                parent = index.parents.get(node)
                # `.resolve` / `.parents` are links of the chain only with their call/subscript
                grand = index.parents.get(parent) if isinstance(parent, ast.Attribute) else None
                for link in (parent, grand):
                    link_level = _level(link, files) if link is not None else None
                    if link_level is not None:
                        node, level = link, link_level
                        break
                else:
                    break
            if is_module:
                what = "repo module __file__"
                level = depth  # a src/ module is inside the checkout: the root, whatever the chain
            elif level < depth:
                continue
            else:
                what = "__file__ chain" if level == depth else "__file__ chain above the root"
        prefix = [".."] * (level - depth)
        segments, outer = _joins(node, index.parents)
        if _is_fixture(prefix, segments):
            continue
        name = _assigned_name(outer, index.parents)
        if by_use and name is not None and _uses_only_fixtures(index, name, prefix + segments):
            continue
        out.append((getattr(node, "lineno", 0), what, name, prefix + segments))
    return out


def _is_test_module(rel: Path) -> bool:
    return rel.name.startswith("test_") or rel.name.endswith("_test.py")


def _parse(path: Path, needles: tuple[str, ...]) -> ast.AST | None:
    """Parse ``path`` only when its text contains one of ``needles`` (most modules do not)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if not any(needle in text for needle in needles):
        return None
    try:
        return ast.parse(text, filename=str(path))
    except SyntaxError:
        return None


def _modules(root: Path) -> list[Path]:
    tests = root / "tests"
    return sorted(
        p
        for p in tests.rglob("*.py")
        if "fixtures" not in p.relative_to(tests).parts[:1] and "__pycache__" not in p.parts
    )


def root_constants(root: Path) -> dict[str, set[str]]:
    """Module-level names in non-test modules under tests/ bound to a root anchor."""
    out: dict[str, set[str]] = {}
    for path in _modules(root):
        rel = path.relative_to(root)
        if _is_test_module(rel):
            continue
        tree = _parse(path, _NEEDLES)
        if tree is None:
            continue
        names = {
            name
            for _line, _what, name, _prefix in _anchors(
                rel.as_posix(), _Index(tree), by_use=False, root=root
            )
            if name is not None
        }
        module_level = {
            t.id
            for stmt in tree.body  # type: ignore[attr-defined]
            if isinstance(stmt, (ast.Assign, ast.AnnAssign))
            for t in (stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target])
            if isinstance(t, ast.Name)
        }
        if names & module_level:
            out[rel.as_posix()] = names & module_level
    return out


def _import_target(root: Path, rel: Path, node: ast.ImportFrom) -> str | None:
    if node.level:
        base = (root / rel).parent
        for _ in range(node.level - 1):
            base = base.parent
        parts = node.module.split(".") if node.module else []
        cand = base.joinpath(*parts).with_suffix(".py") if parts else base / "__init__.py"
        return cand.relative_to(root).as_posix() if cand.is_file() else None
    if not node.module:
        return None
    parts = node.module.split(".")
    for base in (root / "tests", root):
        cand = base.joinpath(*parts).with_suffix(".py")
        if cand.is_file():
            return cand.relative_to(root).as_posix()
        init = base.joinpath(*parts, "__init__.py")
        if init.is_file():
            return init.relative_to(root).as_posix()
    return None


def findings(root: Path) -> list[Finding]:
    constants = root_constants(root)
    needles = _NEEDLES + tuple(Path(module).stem for module in constants)
    out: list[Finding] = []
    for path in _modules(root):
        rel = path.relative_to(root)
        if not _is_test_module(rel):
            continue
        tree = _parse(path, needles)
        if tree is None:
            continue
        index = _Index(tree)
        if index.declares:
            continue
        found = [
            Finding(rel.as_posix(), line, what)
            for line, what, _n, _p in _anchors(rel.as_posix(), index, root=root)
        ]
        for node in index.imports:
            target = _import_target(root, rel, node)
            if target is None or target not in constants:
                continue
            for alias in node.names:
                if alias.name in constants[target] and not _uses_only_fixtures(
                    index, alias.asname or alias.name, []
                ):
                    found.append(
                        Finding(rel.as_posix(), node.lineno, f"imported {target}:{alias.name}")
                    )
        out.extend(sorted(set(found)))
    return out


def _allowlist(root: Path) -> tuple[dict[str, str], set[str], list[str]]:
    path = root / ALLOWLIST
    errors: list[str] = []
    if not path.is_file():
        return {}, set(), errors
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    allow: dict[str, str] = {}
    for entry in data.get("allow", []):
        module, reason = entry.get("path"), (entry.get("reason") or "").strip()
        if not module or not reason:
            errors.append(f"{ALLOWLIST.as_posix()}: [[allow]] entry {entry!r} needs path + reason")
            continue
        allow[module] = reason
    table = data.get("pending", {})
    pending = set(table.get("modules", []))
    for name, sub in table.items():  # a [pending.<name>] sub-table drains under its own bead
        if not isinstance(sub, dict):
            continue
        for key in sorted(set(sub) - {"bead", "reason", "modules"}):
            errors.append(f"{ALLOWLIST.as_posix()}: [pending.{name}] has unknown key {key!r}")
        pending.update(sub.get("modules", []))
    return allow, pending, errors


def check(root: Path = ROOT) -> list[str]:
    allow, pending, errors = _allowlist(root)
    found = findings(root)
    flagged = {f.path for f in found}
    for f in found:
        if f.path not in allow and f.path not in pending:
            errors.append(f.render())
    for module in sorted((set(allow) | pending) - flagged):
        errors.append(
            f"{ALLOWLIST.as_posix()}: stale entry {module} (no undeclared root anchor any more); "
            "delete it"
        )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--list", action="store_true", help="print every module with an undeclared root anchor"
    )
    args = parser.parse_args(argv)
    if args.list:
        for module in sorted({f.path for f in findings(args.root)}):
            print(module)
        return 0
    errors = check(args.root)
    for line in errors:
        print(line, file=sys.stderr)
    if errors:
        print(f"check_data_read_anchors: {len(errors)} problem(s)", file=sys.stderr)
        return 1
    print("check_data_read_anchors: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
