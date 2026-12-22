"""Architecture contract: the validation run store is reached only through its port (bh-987m0n).

Every module except the filesystem adapter (``modules/work/adapters/run_store_fs.py``) reaches
validation runs through ``RunRecordStore`` (composed by ``validation_records.run_store``) or, for
the few fail-closed scanners that must inspect files themselves (private-path inventory, local
reclaim, verify markers, the triage summary's legacy import), through the adapter's layout
helpers. Concretely, outside the adapter no module may:

R1  join the ``runs`` path segment itself (``x / "runs"``, ``os.path.join(..., "runs", ...)`` or
    any call that also names ``"validation"``);
R2  spell a ``validation/runs`` path in a string constant (placeholder templates such as
    ``validation/runs/<run-id>/...`` in the private-path migration inventory are documentation,
    and ``validation/runs/.summary`` is the triage summary store that shares the artifact root);
R3  construct ``FilesystemRunStore`` -- only the composition root (``validation_records``) picks
    the adapter, so the SQLite index adapter (``run_store_index``, bh-p65vt6) plugs in at one
    place. That adapter wraps the filesystem store and reads manifests itself (read only, never a
    write: ``test_run_store_index.py`` pins the audit trail) through the public layout helpers,
    so it passes these rules like any other module;
R4  use the adapter's raw read/write primitives or private state (anything not in
    ``_PUBLIC_ADAPTER_NAMES``): manifests are read and written through the port.

Stdlib AST only; the source is never imported.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).parents[4] / "src" / "beadhive"
ADAPTER = Path("modules/work/adapters/run_store_fs.py")
COMPOSITION_ROOT = Path("validation_records.py")
ADAPTER_MODULE = "beadhive.modules.work.adapters.run_store_fs"

#: The adapter surface other modules may touch: layout helpers, the scope cache the release
#: push and selective validation open, and the primitives the composition root reuses for its
#: non-run records (advisory files, artifact allocation, ids).
_PUBLIC_ADAPTER_NAMES = frozenset(
    {
        "FilesystemRunStore",
        "MANIFEST_NAME",
        "RUNS_DIRNAME",
        "allocate_artifacts",
        "artifact_runs_dir",
        "atomic_json",
        "control_runs_dir",
        "manifest_cache",
        "manifest_path",
        "new_id",
    }
)
_RUNS_PATH = re.compile(r"(^|/)validation/runs(/|$)")


def _is_str(node: ast.AST, value: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def _adapter_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Names bound to the adapter module, and names imported from it directly."""
    modules: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if module.endswith("work.adapters") and alias.name == "run_store_fs":
                    modules.add(alias.asname or alias.name)
                elif module.endswith("work.adapters.run_store_fs"):
                    names.add(alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == ADAPTER_MODULE and alias.asname:
                    modules.add(alias.asname)
    return modules, names


def violations(relative: Path, source: str) -> list[str]:
    """Every R1-R4 breach in one module's source (empty for the adapter itself)."""
    if relative == ADAPTER:
        return []
    tree = ast.parse(source, filename=str(relative))
    docstrings = _docstrings(tree)
    adapter_modules, imported = _adapter_aliases(tree)
    found: list[str] = []

    def report(node: ast.AST, rule: str, what: str) -> None:
        found.append(f"{relative}:{getattr(node, 'lineno', 0)}: {rule} {what}")

    for name in sorted(imported - _PUBLIC_ADAPTER_NAMES):
        report(tree, "R4", f"imports adapter internal {name!r}")
    if "FilesystemRunStore" in imported and relative != COMPOSITION_ROOT:
        report(tree, "R3", "imports FilesystemRunStore outside the composition root")
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if _is_str(node.left, "runs") or _is_str(node.right, "runs"):
                report(node, "R1", "joins the 'runs' segment")
        elif isinstance(node, ast.Call):
            args = list(node.args)
            if any(_is_str(arg, "runs") for arg in args) and (
                any(_is_str(arg, "validation") for arg in args)
                or (isinstance(node.func, ast.Attribute) and node.func.attr in {"join", "joinpath"})
            ):
                report(node, "R1", "joins the 'runs' segment")
            func = node.func
            constructs = (isinstance(func, ast.Name) and func.id == "FilesystemRunStore") or (
                isinstance(func, ast.Attribute) and func.attr == "FilesystemRunStore"
            )
            if constructs and relative != COMPOSITION_ROOT:
                report(node, "R3", "constructs FilesystemRunStore outside the composition root")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            if (
                id(node) not in docstrings
                and _RUNS_PATH.search(text)
                and "<" not in text
                and "validation/runs/.summary" not in text
            ):
                report(node, "R2", f"spells the run store path {text!r}")
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in adapter_modules
            and node.attr not in _PUBLIC_ADAPTER_NAMES
        ):
            report(node, "R4", f"uses adapter internal {node.attr!r}")
    return found


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_no_module_outside_the_adapter_touches_the_run_store_directly() -> None:
    breaches = [
        breach
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
        if "__pycache__" not in path.parts
        for breach in violations(path.relative_to(SOURCE_ROOT), path.read_text(encoding="utf-8"))
    ]
    assert breaches == [], "\n".join(breaches)


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_the_adapter_and_composition_root_are_where_the_contract_says() -> None:
    assert (SOURCE_ROOT / ADAPTER).is_file()
    assert "def run_store(" in (SOURCE_ROOT / COMPOSITION_ROOT).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ('root = base / "runs"\n', "R1"),
        ('import os\np = os.path.join(common, "bh", "validation", "runs", rid)\n', "R1"),
        ('kind = _descendant_kind(root, "validation", "runs")\n', "R1"),
        ('STORE = ".bh/validation/runs"\n', "R2"),
        (
            "from .modules.work.adapters import run_store_fs\nrun_store_fs.read_manifest(p, r)\n",
            "R4",
        ),
        ("from .modules.work.adapters.run_store_fs import _MANIFEST_CACHE\n", "R4"),
        (
            "from .modules.work.adapters import run_store_fs\n"
            "store = run_store_fs.FilesystemRunStore(root)\n",
            "R3",
        ),
    ],
)
def test_the_rule_catches_each_kind_of_direct_access(source: str, rule: str) -> None:
    found = violations(Path("some_module.py"), source)
    assert found and all(f" {rule} " in line for line in found), found


@pytest.mark.parametrize(
    "source",
    [
        'payload = {"tree": tree, "runs": runs}\nrows = data.get("runs")\n',
        'TARGET = Path("validation/runs/<run-id>/manifest.json")\n',
        'STORE_REL = ".bh/validation/runs/.summary"\n',
        '"""Docs may name .bh/validation/runs freely."""\n',
        "from .modules.work.adapters import run_store_fs\n"
        "path = run_store_fs.manifest_path(root, run_id)\n",
    ],
)
def test_the_rule_allows_json_keys_templates_and_layout_helpers(source: str) -> None:
    assert violations(Path("some_module.py"), source) == []


def test_the_composition_root_may_construct_the_adapter() -> None:
    source = (
        "from .modules.work.adapters import run_store_fs\n"
        "store = run_store_fs.FilesystemRunStore(root)\n"
    )
    assert violations(COMPOSITION_ROOT, source) == []
