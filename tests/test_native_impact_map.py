from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from scripts.check_native_impact_map import ROOT_COMPOSITION_KEY, STATEFUL_KEY, check

from beadhive.adapters.impact_paths import (
    PACKAGE_TESTS,
    ROOT_COMPOSITION,
    PathsImpactBackend,
    root_composition_package_patterns,
)
from beadhive.bootstrap.impact import attest_keys, impact_resolver
from beadhive.modules.config.contracts import AttestConfig
from beadhive.modules.work.contracts.impact_resolution import FailClosedResolver
from beadhive.modules.work.domain.impact import AttestKey, ChangedPath


def _repo(tmp_path: Path, *, root_depends_on_core: bool = True) -> Path:
    repo = tmp_path / "repo"
    core = repo / "packages/beadhive-core"
    client = repo / "packages/beadhive-example"
    core.mkdir(parents=True)
    client.mkdir(parents=True)
    dependency = 'dependencies = ["beadhive-core"]\n' if root_depends_on_core else ""
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "root"\nversion = "1"\n'
        f"{dependency}"
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n'
    )
    (core / "pyproject.toml").write_text('[project]\nname = "beadhive-core"\nversion = "1"\n')
    (client / "pyproject.toml").write_text('[project]\nname = "beadhive-example"\nversion = "1"\n')
    return repo


def _attest(*, composition: str = ROOT_COMPOSITION) -> AttestConfig:
    return AttestConfig.model_validate(
        {
            "impact": {"backend": "paths"},
            "keys": [
                {
                    "name": "stateful",
                    "cmd": "just attest-stateful",
                    "selectors": {"paths": "src/*\ntests/*"},
                },
                {
                    "name": "integration",
                    "cmd": "just attest-integration",
                    "selectors": {"paths": "src/*\ntests/*"},
                },
                {
                    "name": "demos",
                    "cmd": "just attest-demos",
                    "selectors": {"paths": "src/*\nscripts/*"},
                },
                {
                    "name": "root-composition",
                    "cmd": "just attest-root-composition",
                    "selectors": {
                        "paths": f"src/*\ntests/*\nscripts/*\nREADME.md\n"
                        f"docs/design/*.md\npackages/_template/*\n{composition}"
                    },
                },
                {
                    "name": "packages",
                    "cmd": "just attest-packages",
                    "selectors": {
                        "paths": "\n".join(
                            (
                                "packages/_template/*",
                                "packages/beadhive-beads-client/*",
                                "packages/beadhive-core/*",
                                "packages/beadhive-plugins/*",
                                "packages/beadhive-worktrees/*",
                                "pyproject.toml",
                                "uv.lock",
                                "justfile",
                                "scripts/*",
                            )
                        )
                    },
                },
                {
                    "name": "hq-storage",
                    "cmd": "just attest-hq-storage",
                    "selectors": {
                        "paths": "\n".join(
                            (
                                "packages/beadhive-hq-storage/*",
                                "packages/beadhive-hq-storage-dolt/*",
                                "pyproject.toml",
                                "uv.lock",
                                "justfile",
                                "scripts/*",
                            )
                        )
                    },
                },
                {
                    "name": "bd-cli",
                    "cmd": "just attest-bd-cli",
                    "selectors": {
                        "paths": "\n".join(
                            (
                                "packages/beadhive-bd-cli/*",
                                "packages/beadhive-core/*",
                                "packages/beadhive-beads-client/*",
                                "pyproject.toml",
                                "uv.lock",
                                "justfile",
                                "scripts/*",
                            )
                        )
                    },
                },
            ],
        }
    )


def test_optional_extras_count_as_root_workspace_dependencies(tmp_path: Path) -> None:
    repo = _repo(tmp_path, root_depends_on_core=False)
    with (repo / "pyproject.toml").open("a") as manifest:
        manifest.write('[project.optional-dependencies]\ncore = ["beadhive-core"]\n')

    errors = check(repo, _attest(composition="src/*"), ("packages/beadhive-core/core.py",))

    assert any(error.startswith("root-composition: root depends") for error in errors)


def test_optional_dependency_change_selects_root_composition(tmp_path: Path) -> None:
    repo = _repo(tmp_path, root_depends_on_core=False)
    with (repo / "pyproject.toml").open("a") as manifest:
        manifest.write('[project.optional-dependencies]\ncore = ["beadhive-core"]\n')
    keys = (
        AttestKey(
            "root-composition",
            "just attest-root-composition",
            selectors={"paths": ROOT_COMPOSITION},
        ),
        AttestKey(
            "packages", "just attest-packages", selectors={"paths": "packages/beadhive-core/*"}
        ),
    )

    receipt = FailClosedResolver(
        PathsImpactBackend(), _Diff("packages/beadhive-core/optional.py")
    ).resolve(str(repo), "base", "head", keys)

    assert receipt.invalidated_keys == ("packages", "root-composition")
    assert receipt.fallback_reason == ""


def test_coverage_rejects_unmatched_tracked_path(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    errors = check(repo, _attest(), ("packages/beadhive-core/core.py", "unowned/file.xyz"))
    assert any("unowned/file.xyz" in error for error in errors)


def test_root_dependency_requires_derived_rule_on_root_composition(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    errors = check(repo, _attest(composition="src/*"), ("packages/beadhive-core/core.py",))
    assert any(error.startswith("root-composition: root depends") for error in errors)


def test_non_dependency_package_needs_only_packages_rule(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    package = repo / "packages" / "beadhive-plugins"
    package.mkdir()
    (package / "pyproject.toml").write_text('[project]\nname = "beadhive-plugins"\nversion = "1"\n')

    assert check(repo, _attest(), ("packages/beadhive-plugins/plugin.py",)) == []


def test_new_package_path_is_uncovered_until_cataloged(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    errors = check(repo, _attest(), ("packages/new-package/module.py",))
    receipt = FailClosedResolver(
        PathsImpactBackend(), _Diff("packages/new-package/module.py")
    ).resolve(str(repo), "base", "head", attest_keys(_attest()))

    assert errors == ["tracked paths have no native impact owner: packages/new-package/module.py"]
    assert receipt.invalidated_keys == (
        "bd-cli",
        "demos",
        "hq-storage",
        "integration",
        "packages",
        "root-composition",
        "stateful",
    )
    assert receipt.unaffected_keys == ()
    assert receipt.unowned_paths == ("packages/new-package/module.py",)
    assert {evidence.reason for evidence in receipt.evidence.values()} == {"unowned-path"}


class _Diff:
    def __init__(self, path: str = "packages/beadhive-example/plugin.py") -> None:
        self.path = path

    def tree_of(self, _repo: str, rev: str) -> str:
        return rev

    def changed_paths(self, _repo: str, _base: str, _head: str):
        return (ChangedPath(self.path),)


def test_root_dependency_change_selects_packages_and_root_composition_only(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    keys = (
        AttestKey("stateful", "just attest-stateful", selectors={"paths": "src/*"}),
        AttestKey("integration", "just attest-integration", selectors={"paths": "src/*"}),
        AttestKey("demos", "just attest-demos", selectors={"paths": "src/*"}),
        AttestKey(
            "root-composition",
            "just attest-root-composition",
            selectors={"paths": ROOT_COMPOSITION},
        ),
        AttestKey(
            "packages", "just attest-packages", selectors={"paths": "packages/beadhive-core/*"}
        ),
    )
    receipt = FailClosedResolver(
        PathsImpactBackend(), _Diff("packages/beadhive-core/core.py")
    ).resolve(str(repo), "base", "head", keys)
    assert receipt.invalidated_keys == ("packages", "root-composition")
    assert receipt.unaffected_keys == ("demos", "integration", "stateful")


def test_bd_cli_change_selects_dedicated_key_and_root_composition(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    package = repo / "packages" / "beadhive-bd-cli"
    package.mkdir()
    (package / "pyproject.toml").write_text('[project]\nname = "beadhive-bd-cli"\nversion = "1"\n')
    with (repo / "pyproject.toml").open("a") as manifest:
        manifest.write('[dependency-groups]\ncli = ["beadhive-bd-cli"]\n')

    receipt = FailClosedResolver(
        PathsImpactBackend(), _Diff("packages/beadhive-bd-cli/src/route.py")
    ).resolve(str(repo), "base", "head", attest_keys(_attest()))

    assert receipt.invalidated_keys == ("bd-cli", "root-composition")
    assert "packages" in receipt.unaffected_keys
    assert receipt.fallback_reason == ""


@pytest.mark.reads_repo(paths=["packages/**", "pyproject.toml"])
@pytest.mark.parametrize(
    ("path", "expected"),
    (
        (
            "packages/beadhive-core/src/change.py",
            ("bd-cli", "packages", "root-composition"),
        ),
        (
            "packages/beadhive-beads-client/src/change.py",
            ("bd-cli", "packages", "root-composition"),
        ),
        (
            "packages/beadhive-worktrees/src/change.py",
            ("packages", "root-composition"),
        ),
        (
            "packages/beadhive-bd-cli/src/change.py",
            ("bd-cli", "root-composition"),
        ),
    ),
)
def test_realistic_package_dependency_selection(path: str, expected: tuple[str, ...]) -> None:
    root = Path(__file__).parents[1]

    receipt = FailClosedResolver(PathsImpactBackend(), _Diff(path)).resolve(
        str(root), "base", "head", attest_keys(_attest())
    )

    assert receipt.invalidated_keys == expected
    assert receipt.fallback_reason == ""


@pytest.mark.reads_repo(paths=["packages/**", "pyproject.toml"])
@pytest.mark.parametrize("path", ("pyproject.toml", "uv.lock"))
def test_root_dependency_metadata_invalidates_bd_cli(path: str) -> None:
    root = Path(__file__).parents[1]

    receipt = FailClosedResolver(PathsImpactBackend(), _Diff(path)).resolve(
        str(root), "base", "head", attest_keys(_attest())
    )

    assert "bd-cli" in receipt.invalidated_keys
    assert receipt.fallback_reason == ""


@pytest.mark.reads_repo(paths=["packages/**", "pyproject.toml"])
@pytest.mark.parametrize(
    "path",
    (
        "pyproject.toml",
        "uv.lock",
        "justfile",
        "scripts/hermetic.sh",
        # The isolation port the hermetic.sh shim runs (bh-q41n0z): the same fence, same keys.
        "scripts/isolate",
        "scripts/isolation.py",
        "scripts/isolation-profiles.toml",
        "scripts/test-watchdog.py",
        "scripts/pytest_with_report.py",
        "scripts/native_package_tests.py",
    ),
)
def test_shared_package_gate_inputs_invalidate_both_package_keys(path: str) -> None:
    root = Path(__file__).parents[1]

    receipt = FailClosedResolver(PathsImpactBackend(), _Diff(path)).resolve(
        str(root), "base", "head", attest_keys(_attest())
    )

    assert {"packages", "bd-cli"} <= set(receipt.invalidated_keys)
    assert receipt.fallback_reason == ""


@pytest.mark.reads_repo(paths=["packages/**", "pyproject.toml"])
def test_root_source_invalidates_root_composition_not_packages() -> None:
    root = Path(__file__).parents[1]

    receipt = FailClosedResolver(
        PathsImpactBackend(), _Diff("src/beadhive/bootstrap/cli.py")
    ).resolve(str(root), "base", "head", attest_keys(_attest()))

    assert "root-composition" in receipt.invalidated_keys
    assert "packages" in receipt.unaffected_keys
    assert "bd-cli" in receipt.unaffected_keys
    assert receipt.fallback_reason == ""


@pytest.mark.reads_repo(paths=["packages/**", "pyproject.toml"])
def test_release_readme_invalidates_root_composition_only() -> None:
    root = Path(__file__).parents[1]

    receipt = FailClosedResolver(PathsImpactBackend(), _Diff("README.md")).resolve(
        str(root), "base", "head", attest_keys(_attest())
    )

    assert receipt.invalidated_keys == ("root-composition",)
    assert receipt.fallback_reason == ""


@pytest.mark.reads_repo(paths=["packages/**", "pyproject.toml"])
def test_worktree_compatibility_ledger_invalidates_root_composition() -> None:
    root = Path(__file__).parents[1]

    receipt = FailClosedResolver(
        PathsImpactBackend(), _Diff("docs/design/worktree-compatibility-removal-ledger.md")
    ).resolve(str(root), "base", "head", attest_keys(_attest()))

    assert receipt.invalidated_keys == ("root-composition",)
    assert receipt.fallback_reason == ""


def test_dependency_group_counts_as_root_workspace_dependency(tmp_path: Path) -> None:
    repo = _repo(tmp_path, root_depends_on_core=False)
    with (repo / "pyproject.toml").open("a") as manifest:
        manifest.write('[dependency-groups]\ncore = ["beadhive-core"]\n')

    assert root_composition_package_patterns(repo) == ("packages/beadhive-core/*",)


def test_wheel_vendored_root_counts_as_root_workspace_dependency(tmp_path: Path) -> None:
    repo = _repo(tmp_path, root_depends_on_core=False)
    with (repo / "pyproject.toml").open("a") as manifest:
        manifest.write(
            '[tool.hatch.build.targets.wheel]\npackages = ["src/root", '
            '"packages/beadhive-core/src/beadhive_core"]\n'
        )

    assert root_composition_package_patterns(repo) == ("packages/beadhive-core/*",)


@pytest.mark.reads_repo(paths=["packages/**", "pyproject.toml"])
def test_real_root_composition_maps_all_consumed_workspace_packages() -> None:
    root = Path(__file__).parents[1]
    expected = {f"packages/{package}/*" for package in PACKAGE_TESTS}

    assert set(root_composition_package_patterns(root)) == expected
    assert expected == {
        "packages/beadhive-backfill/*",
        "packages/beadhive-bd-cli/*",
        "packages/beadhive-beadlog-xtdb/*",
        "packages/beadhive-beads-client/*",
        "packages/beadhive-core/*",
        "packages/beadhive-gascity/*",
        "packages/beadhive-hq-storage-dolt/*",
        "packages/beadhive-hq-storage/*",
        "packages/beadhive-plugin-sdk/*",
        "packages/beadhive-plugins/*",
        "packages/beadhive-tracker-github/*",
        "packages/beadhive-validation-broker/*",
        "packages/beadhive-worktrees/*",
        "packages/beadlog-sources/*",
        "packages/beadlog-xtdb/*",
        "packages/beadlog/*",
    }
    key = AttestKey(
        "root-composition",
        "just attest-root-composition",
        selectors={"paths": ROOT_COMPOSITION},
    )
    for package in PACKAGE_TESTS:
        receipt = FailClosedResolver(
            PathsImpactBackend(), _Diff(f"packages/{package}/src/change.py")
        ).resolve(str(root), "base", "head", (key,))
        assert receipt.invalidated_keys == ("root-composition",), package
        assert receipt.fallback_reason == "", package


def test_root_change_still_selects_every_root_key(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    keys = tuple(
        AttestKey(name, f"just attest-{name}", selectors={"paths": "src/*"})
        for name in (
            "unit",
            "stateful",
            "integration",
            "architecture-contracts",
            "demos",
            "root-composition",
        )
    )
    receipt = FailClosedResolver(PathsImpactBackend(), _Diff("src/beadhive/work.py")).resolve(
        str(repo), "base", "head", keys
    )
    assert receipt.invalidated_keys == (
        "architecture-contracts",
        "demos",
        "integration",
        "root-composition",
        "stateful",
        "unit",
    )
    assert receipt.unaffected_keys == ()


def test_unresolvable_root_composition_falls_back_to_full_selection(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "pyproject.toml").write_text("not valid toml = [")
    keys = (
        AttestKey("stateful", "just attest-stateful", selectors={"paths": "src/*"}),
        AttestKey(
            "root-composition",
            "just attest-root-composition",
            selectors={"paths": ROOT_COMPOSITION},
        ),
        AttestKey("packages", "just attest-packages", selectors={"paths": "packages/*"}),
    )
    receipt = FailClosedResolver(PathsImpactBackend(), _Diff()).resolve(
        str(repo), "base", "head", keys
    )
    assert receipt.invalidated_keys == ("packages", "root-composition", "stateful")
    assert receipt.unaffected_keys == ()
    assert "TOMLDecodeError" in receipt.fallback_reason


def test_missing_package_test_mapping_falls_back_to_full_selection(tmp_path: Path) -> None:
    repo = _repo(tmp_path, root_depends_on_core=False)
    missing = repo / "packages" / "missing"
    missing.mkdir()
    (missing / "pyproject.toml").write_text(
        '[project]\nname = "beadhive-unregistered-root-dependency"\nversion = "1"\n'
    )
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "root"\nversion = "1"\n'
        'dependencies = ["beadhive-unregistered-root-dependency"]\n'
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n'
    )
    keys = (
        AttestKey("stateful", "just attest-stateful", selectors={"paths": "src/*"}),
        AttestKey(
            "root-composition",
            "just attest-root-composition",
            selectors={"paths": ROOT_COMPOSITION},
        ),
        AttestKey("packages", "just attest-packages", selectors={"paths": "packages/*"}),
    )

    receipt = FailClosedResolver(PathsImpactBackend(), _Diff("packages/missing/new.py")).resolve(
        str(repo), "base", "head", keys
    )

    assert receipt.invalidated_keys == ("packages", "root-composition", "stateful")
    assert receipt.unaffected_keys == ()
    assert "lack PACKAGE_TESTS mappings" in receipt.fallback_reason

    errors = check(repo, _attest(), ("packages/missing/new.py",))
    assert errors == [
        "root-composition impact is unresolved: root workspace dependencies lack "
        "PACKAGE_TESTS mappings: beadhive-unregistered-root-dependency"
    ]


def test_catalog_key_set_must_match_attest_recipes() -> None:
    from scripts.check_attest_catalog import KEY_RECIPES, catalog_key_errors

    assert catalog_key_errors(KEY_RECIPES) == []
    without = [name for name in KEY_RECIPES if name != "hq-storage"]
    assert any("hq-storage" in error for error in catalog_key_errors(without))
    assert any("extra" in error for error in catalog_key_errors([*KEY_RECIPES, "extra"]))


def _structural_attest(structural_paths: str) -> AttestConfig:
    return AttestConfig.model_validate(
        {
            "impact": {"backend": "paths"},
            "keys": [
                {
                    "name": "stateful",
                    "cmd": "just attest-stateful",
                    "selectors": {"paths": "src/*\ntests/*\nscripts/*"},
                },
                {
                    "name": "architecture-contracts",
                    "cmd": "just attest-architecture-contracts",
                    "selectors": {"paths": structural_paths},
                },
            ],
        }
    )


def test_architecture_contracts_must_cover_every_stateful_selector(tmp_path: Path) -> None:
    repo = _repo(tmp_path, root_depends_on_core=False)
    covered = check(repo, _structural_attest("src/*\ntests/*\nscripts/*\njustfile"), ())
    assert not [error for error in covered if "architecture-contracts" in error]

    drifted = check(repo, _structural_attest("src/*\ntests/*"), ())
    assert any(
        "'scripts/*' is not covered by architecture-contracts" in error for error in drifted
    ), drifted


_ROOT_PYTEST_KEYS = (ROOT_COMPOSITION_KEY, STATEFUL_KEY)

# Selector snapshot of the live catalog's keys that matter here (read from the factory's config on
# 2026-12-08, never written back).  The live catalog is checked against real tracked files by
# scripts/check_native_impact_map.py; this snapshot lets the real resolver path run hermetically.
_LIVE_SNAPSHOT = {
    "docs": "*.md",
    STATEFUL_KEY: (
        "src/*\ntests/*\nscripts/*\ndocs/design/*.json\ndocs/proof/*.json\ndocs/schemas/*.json\n"
        "docs/schemas/*.jsonl\npyproject.toml\nuv.lock\njustfile\nserver.json"
    ),
    ROOT_COMPOSITION_KEY: (
        "src/*\ntests/*\nscripts/*\ndocs/design/*.json\ndocs/proof/*.json\ndocs/schemas/*.json\n"
        "docs/schemas/*.jsonl\ndocs/design/*.md\nREADME.md\npyproject.toml\nuv.lock\njustfile\n"
        f"packages/_template/*\n{ROOT_COMPOSITION}"
    ),
}


def _live_snapshot_attest() -> AttestConfig:
    return AttestConfig.model_validate(
        {
            "impact": {"backend": "paths"},
            "keys": [
                {"name": name, "cmd": f"just attest-{name}", "selectors": {"paths": paths}}
                for name, paths in _LIVE_SNAPSHOT.items()
            ],
        }
    )


def _git_change(tmp_path: Path, path: str) -> tuple[Path, str, str]:
    """A real git repo whose HEAD modifies ``path`` over its base commit."""
    repo = _repo(tmp_path)
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("one\n")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    target.write_text("two\n")
    git("commit", "-q", "-am", "change")
    return repo, base, git("rev-parse", "HEAD")


def _select(tmp_path: Path, path: str):
    """Select keys through the production binding (impact_resolver: real git diff, the real
    FailClosedResolver and PathsImpactBackend), as bh work check does."""
    repo, base, head = _git_change(tmp_path, path)
    attest = _live_snapshot_attest()
    receipt = impact_resolver(attest, repo=str(repo)).resolve(
        str(repo), base, head, attest_keys(attest)
    )
    return receipt


@pytest.mark.parametrize(
    "path",
    [
        "src/beadhive/work_merge.py",
        "src/beadhive/worktree.py",
        "src/beadhive/work_shared_land.py",
    ],
)
def test_root_module_change_selects_every_root_pytest_key(tmp_path: Path, path: str) -> None:
    receipt = _select(tmp_path, path)

    assert receipt.fallback_reason == ""
    assert set(_ROOT_PYTEST_KEYS) <= set(receipt.invalidated_keys), receipt.invalidated_keys


def test_docs_only_change_selects_no_root_pytest_key(tmp_path: Path) -> None:
    receipt = _select(tmp_path, "docs/guide.md")

    assert receipt.invalidated_keys == ("docs",)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # root-composition legitimately owns the README and the design prose; stateful does not.
        ("README.md", {"docs", ROOT_COMPOSITION_KEY}),
        ("docs/design/notes.md", {"docs", ROOT_COMPOSITION_KEY}),
    ],
)
def test_root_composition_docs_select_only_root_composition(
    tmp_path: Path, path: str, expected: set[str]
) -> None:
    receipt = _select(tmp_path, path)

    assert set(receipt.invalidated_keys) == expected
    assert STATEFUL_KEY not in receipt.invalidated_keys


def test_catalog_check_rejects_root_module_that_selects_no_root_pytest_key(tmp_path: Path) -> None:
    narrowed = _attest().model_dump()
    for key in narrowed["keys"]:
        if key["name"] == "stateful":
            key["selectors"] = {"paths": "tests/*"}
    errors = check(
        _repo(tmp_path),
        AttestConfig.model_validate(narrowed),
        ("src/beadhive/work_merge.py", "src/beadhive/worktree.py"),
    )

    assert any(
        error.startswith("stateful: these root source modules") and "work_merge.py" in error
        for error in errors
    )
    assert not any(
        error.startswith("root-composition: these root source modules") for error in errors
    )


@pytest.mark.reads_repo(paths=["**"])
def test_native_impact_map_reads_only_tracked_files_with_empty_home(tmp_path: Path) -> None:
    """The gate runs on a runner with no bh config or fleet (bh-dyl0ba): an empty HOME passes.

    An explicit empty ``BH_HOME`` (no config, no registered hive) is the q442v row 6 runner
    shape (bh-whwszb); the check must neither need nor create anything under it.
    """
    import os
    import sys

    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "home"
    home.mkdir()
    bh_home = tmp_path / "bh-home"
    bh_home.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if key in ("PATH", "LANG", "LC_ALL", "PYTHONPATH", "VIRTUAL_ENV")
    }
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), BH_HOME=str(bh_home))

    result = subprocess.run(
        [sys.executable, "scripts/check_native_impact_map.py"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "native-impact-map: OK" in result.stdout
    assert not (home / ".beadhive").exists()
    assert not any(bh_home.iterdir())


def _snapshot_main(tmp_path: Path, mutate) -> subprocess.CompletedProcess[str]:
    """Run the real script against a copy of the snapshot that ``mutate`` edited."""
    import json
    import sys

    root = Path(__file__).resolve().parents[1]
    path = root / "docs/design/attest-catalog-snapshot-v1.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document["attest"])
    edited = tmp_path / "snapshot.json"
    edited.write_text(json.dumps(document), encoding="utf-8")
    code = (
        "import sys, pathlib; sys.path.insert(0, 'scripts'); import check_native_impact_map as m; "
        "from beadhive.modules.config.contracts import AttestConfig; "
        "import json; "
        f"m.load_snapshot = lambda: AttestConfig.model_validate("
        f"json.loads(pathlib.Path({str(edited)!r}).read_text(encoding='utf-8'))['attest']); "
        "raise SystemExit(m.main())"
    )
    return subprocess.run(
        [sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=False
    )


@pytest.mark.reads_repo(paths=["**"])
def test_snapshot_dropping_a_tracked_operation_fails_and_names_it(tmp_path: Path) -> None:
    def drop(attest: dict) -> None:
        attest["keys"] = [key for key in attest["keys"] if key["name"] != "hq-storage"]

    result = _snapshot_main(tmp_path, drop)

    assert result.returncode == 1
    assert "snapshot is missing attest keys ['hq-storage']" in result.stderr


@pytest.mark.reads_repo(paths=["**"])
def test_snapshot_with_a_changed_command_fails_and_names_the_key(tmp_path: Path) -> None:
    def change(attest: dict) -> None:
        for key in attest["keys"]:
            if key["name"] == "docs":
                key["cmd"] = "just lint-md"

    result = _snapshot_main(tmp_path, change)

    assert result.returncode == 1
    assert "key 'docs' cmd 'just lint-md' != 'just attest-docs'" in result.stderr


@pytest.mark.reads_repo(paths=["**"])
def test_empty_snapshot_key_list_fails_closed(tmp_path: Path) -> None:
    result = _snapshot_main(tmp_path, lambda attest: attest.update(keys=[]))

    assert result.returncode == 1
    assert "carries no attest keys" in result.stderr
