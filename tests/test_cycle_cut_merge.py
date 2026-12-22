"""bh-q1xyzo: two sibling cycle cuts merge with no textual conflict and stay green.

Acceptance rows 1 and 2, on a synthetic repository in ``tmp_path``. One base commit records a
cycle through ``beadhive.config`` four times over. Two branches each cut a different ledgered
feedback edge (the import, its ``[[cycle_exception]]`` block, the ``[cycle_snapshot]`` line it
kept cyclic and the tightened config dependency ledger). ``git merge`` of the two must report no
conflict, and the merged tree must pass the import-boundary check and the generated-evidence
checks that cover those artifacts as committed, with no regeneration. The module inventory is not
committed (generated-artifacts ADR, Amendment 1); its totality check runs on the merged tree.

The copied generators anchor on their own location, so they render the synthetic tree, not the
checkout. Before bh-q1xyzo both branches rewrote the aggregate ``[cycle_snapshot]`` digest and
counts, the config ledger's importer counts and the evidence file's copies of them.

Records stay line-local, so two cuts conflict only when they delete ADJACENT lines (git's merge
treats touching hunks as one conflict); the cut edges here are kept apart by ``middle`` and
``zeta``, as unrelated siblings' edges are in the real ledger.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import check_import_boundaries as boundaries  # noqa: E402

_SCRIPTS = (
    "scripts/check_import_boundaries.py",
    "scripts/config_dependency_ledger.py",
    "scripts/render_module_inventory.py",
)
#: The totality check validates against the committed schema, beside the copied generator.
_INVENTORY_SCHEMA = "docs/design/module-inventory-v1.schema.json"
_EVIDENCE_CHECKER = "scripts/check_generated_evidence.py"
# The copied scripts, the schema and the evidence checker are read here; the inventory child also
# imports beadhive.module_inventory from the installed checkout.
pytestmark = pytest.mark.reads_repo(
    paths=[*_SCRIPTS, _INVENTORY_SCHEMA, _EVIDENCE_CHECKER, "src/beadhive/module_inventory.py"]
)

#: Each feedback edge ``<module> -> beadhive.config`` closes ``beadhive.config -> <module>``.
_MODULES = ("alpha", "middle", "omega", "zeta")
_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}


def _evidence_checker():
    spec = importlib.util.spec_from_file_location(
        "check_generated_evidence_cycle_cut", _REPO_ROOT / _EVIDENCE_CHECKER
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _run(repo: Path, script: str) -> None:
    subprocess.run([sys.executable, script], cwd=repo, capture_output=True, check=True)


def _exception(module: str) -> str:
    return f"""
[[cycle_exception]]
id = "cycle-{module}-config"
status = "active"
importer = "beadhive.{module}"
importer_path = "src/beadhive/{module}.py"
imported_module = "beadhive.config"
symbols = ["beadhive.config"]
target_owner_package = "src/beadhive"
successor = "bh-inqwc"
reason = "fixture feedback edge"
consumer_inventory.production = "fixture"
consumer_inventory.tests = "fixture"
consumer_inventory.docs = "fixture"
consumer_inventory.external = "none"
executable_test = "tests/test_cycle_cut_merge.py"
test_closure = "focused"
introduced_commit = "fixture"
last_verified_commit = "fixture"
expiry_trigger = "cut the fixture edge"
"""


def _write_tree(repo: Path, cyclic: tuple[str, ...]) -> None:
    """Sources and the hand-edited ledger for a tree whose ``cyclic`` modules import config."""
    src = repo / "src" / "beadhive"
    src.mkdir(parents=True, exist_ok=True)
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "config.py").write_text(
        "".join(f"from beadhive import {module}\n" for module in _MODULES), encoding="utf-8"
    )
    for module in _MODULES:
        body = "from beadhive import config\n" if module in cyclic else "VALUE = 1\n"
        (src / f"{module}.py").write_text(body, encoding="utf-8")
    (src / "plain.py").write_text("from beadhive import config\n", encoding="utf-8")
    members = "".join(
        f'  {{ importer_path = "src/beadhive/config.py", imported_module = "beadhive.{module}", '
        f'symbols = ["beadhive.{module}"] }},\n'
        for module in cyclic
    )
    ledger = repo / "docs" / "design" / "import-boundary-exceptions.toml"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(
        # The registered successor keeps the fixture valid under the successor-owner rule that
        # the bh-cgfj0 workstream adds to the checker; the checker on main ignores the table.
        'format_version = 1\n\n[[successor_owner]]\nid = "bh-inqwc"\nkind = "live_bead"\n'
        'scope = "fixture"\nrationale = "fixture successor"\n\n[cycle_snapshot]\nedges = [\n'
        + members
        + "]\n"
        + "".join(_exception(module) for module in cyclic),
        encoding="utf-8",
    )


def _regenerate(repo: Path) -> None:
    _run(repo, "scripts/config_dependency_ledger.py")


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", message)


def _cut(repo: Path, base: str, branch: str, module: str) -> None:
    _git(repo, "checkout", "-q", "-b", branch, base)
    _write_tree(repo, tuple(name for name in _MODULES if name != module))
    _regenerate(repo)
    _commit(repo, f"refactor: cut {module} -> config")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Every git child reads the fixture identity and no host git config: the test's own git
    # calls, the generators' ``git ls-files`` and the evidence checker's subprocesses alike.
    for key, value in _GIT_ENV.items():
        monkeypatch.setenv(key, value)
    repo = tmp_path / "repo"
    for copied in (*_SCRIPTS, _INVENTORY_SCHEMA):
        (repo / copied).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO_ROOT / copied, repo / copied)
    _git(repo.parent, "init", "-q", "-b", "main", str(repo))
    _write_tree(repo, _MODULES)
    design = repo / "docs" / "design"
    (design / "config-module-evidence.json").write_text(
        json.dumps({"baseline_revision": "fixture", "fan_in": {}, "static_test_blast_radius": {}}),
        encoding="utf-8",
    )
    _regenerate(repo)
    _commit(repo, "chore: base with four owned config cycle edges")
    return repo


def test_sibling_cycle_cuts_merge_cleanly_and_the_merged_tree_is_green(repo: Path) -> None:
    _cut(repo, "main", "cut-alpha", "alpha")
    _cut(repo, "main", "cut-omega", "omega")
    for branch in ("cut-alpha", "cut-omega"):  # each sibling is green on its own
        _git(repo, "checkout", "-q", branch)
        ledger = repo / "docs/design/import-boundary-exceptions.toml"
        assert boundaries.check(repo / "src", ledger).errors == ()
        changed = _git(repo, "diff", "--name-only", "main", branch).stdout.split()
        assert {
            "docs/design/import-boundary-exceptions.toml",
            "docs/design/config-consumer-migration-ledger.json",
        } <= set(changed)
        assert not any(path.startswith(".bh/") for path in changed)

    # Row 1: no textual conflict, in docs/design/*.toml or *.json or anywhere else.
    _git(repo, "checkout", "-q", "cut-alpha")
    merged = _git(repo, "merge", "--no-edit", "--no-gpg-sign", "cut-omega", check=False)
    assert merged.returncode == 0, merged.stdout + merged.stderr
    assert _git(repo, "diff", "--name-only", "--diff-filter=U").stdout == ""

    # Row 2: the merged tree is green as committed; nothing is regenerated.
    status_before = _git(repo, "status", "--porcelain").stdout
    result = boundaries.check(repo / "src", repo / "docs/design/import-boundary-exceptions.toml")
    assert result.errors == ()
    assert (result.cyclic_components, result.cyclic_edges) == (1, 4)

    evidence = _evidence_checker()
    wanted = {"config dependency ledger", "config module evidence", "module inventory totality"}
    checks = tuple(check for check in evidence.CHECKS if check.name in wanted)
    assert {check.name for check in checks} == wanted
    outcomes = evidence.run_checks(checks, repo, workers=1)
    failed = [(check.name, outcome.detail) for check, outcome in outcomes if not outcome.ok]
    assert failed == []
    assert _git(repo, "status", "--porcelain").stdout == status_before == ""

    ledger = json.loads(
        (repo / "docs/design/config-consumer-migration-ledger.json").read_text(encoding="utf-8")
    )
    assert ledger["ceilings"]["production_config_importers"] == [
        "src/beadhive/middle.py",
        "src/beadhive/plain.py",
        "src/beadhive/zeta.py",
    ]
