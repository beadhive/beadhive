"""scripts/rust-check-subset.py: the rust key's check-phase test step (bh-xx29pj).

The parity selection by native operation or recording touched, the build's test binaries in
cargo's order, fail-closed on a stale table, and the run loop.  Every collaborator (git, cargo,
the test binaries, the clock) is a fake.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(
    paths=[
        "scripts/rust-check-subset.py",
        "scripts/hermetic.sh",
        "scripts/isolation.py",
        "justfile",
        "crates/**",
        "tests/harness/**",
        "tests/oracle/*.json",
        "tests/oracle/*.md",
        "docs/design/attest-catalog-snapshot-v1.json",
        "src/beadhive/**",
    ]
)

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "rust_check_subset", ROOT / "scripts/rust-check-subset.py"
)
assert _SPEC and _SPEC.loader
subset = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("rust_check_subset", subset)  # dataclasses resolve their module by name
_SPEC.loader.exec_module(subset)

PARITY = ("native_replay", "native_config_write", "native_config_parity", "native_bd")


_SRC = "crates/beadhive/src/"
_OPS = f"{_SRC}native/ops/"


@pytest.mark.parametrize(
    ("changed", "chosen"),
    [
        # An operation's own source: its corpus replays; no other parity binary is concerned.
        ([f"{_OPS}work_show.rs"], {"native_replay"}),
        ([f"{_OPS}hive_context.rs"], {"native_replay"}),
        # The bd passthrough, and the native read path it routes through (bd.rs uses both).
        ([f"{_OPS}bd.rs"], {"native_replay", "native_bd"}),
        ([f"{_OPS}bd/route.rs"], {"native_replay", "native_bd"}),
        ([f"{_OPS}work_read.rs"], {"native_replay", "native_bd"}),
        ([f"{_OPS}beads_api.rs"], {"native_replay", "native_bd"}),
        ([f"{_OPS}config_set.rs"], {"native_replay", "native_config_write"}),
        ([f"{_OPS}config_get.rs"], {"native_replay", "native_config_parity"}),
        # Shared native code, native/config included (capture.rs and bd.rs read it): every one.
        ([f"{_SRC}native/config/yaml.rs"], set(PARITY)),
        ([f"{_SRC}native/mod.rs"], set(PARITY)),
        ([f"{_SRC}catalog.rs"], set(PARITY)),
        # A recording, a template, or the replay's own harness: the replay only.
        (["tests/oracle/corpus/work.ready/cases.json"], {"native_replay"}),
        (["tests/oracle/templates/hive-fx/config.yaml"], {"native_replay"}),
        (["tests/harness/oracle_runner.py"], {"native_replay"}),
        (["tests/harness/isolation_port.py"], {"native_replay"}),
        (["scripts/isolation.py"], {"native_replay"}),
        # A parity binary's own test file, or native_bd's support module.
        (["crates/beadhive/tests/native_config_write.rs"], {"native_config_write"}),
        (["crates/beadhive/tests/support/mod.rs"], {"native_bd"}),
        # The payload's side: config and dispatch reach all four (the replay's delegated cases
        # too); the passthrough reaches the replay and native_bd.
        (["src/beadhive/config_edit.py"], set(PARITY)),
        (["src/beadhive/cli_fastpath.py"], set(PARITY)),
        (["src/beadhive/bd_passthrough_cli.py"], {"native_replay", "native_bd"}),
        (["src/beadhive/bd.py"], {"native_replay", "native_bd"}),
        # Inert: a non-parity test binary, a #[cfg(test)] module, the generator crate, docs.
        (["crates/beadhive/tests/wire_conformance.rs"], set()),
        ([f"{_SRC}runtime/tests.rs"], set()),
        (["crates/bd-api-v0-client-gen/src/main.rs"], set()),
        (["tests/oracle/README.md", "docs/x.md", "src/beadhive/cli.py"], set()),
        ([], set()),
    ],
)
def test_parity_binaries_are_chosen_by_native_operation_or_recording(changed, chosen) -> None:
    selection = subset.select(changed)

    assert set(selection.chosen) == chosen
    assert not selection.doubt
    assert selection.unattributed == ()
    assert {name for name in PARITY if selection.runs(name)} == chosen


@pytest.mark.parametrize(
    "path",
    [
        # Shim code outside the native operations.
        f"{_SRC}runtime/launch.rs",
        f"{_SRC}wire/pyjson.rs",
        f"{_SRC}payload.rs",
        f"{_SRC}process.rs",
        f"{_SRC}main.rs",
        f"{_SRC}lib.rs",
        f"{_SRC}home.rs",
        f"{_SRC}guard.rs",
        f"{_SRC}bd_api_v0/session.rs",
        # Build inputs.
        "crates/beadhive/build.rs",
        "crates/beadhive/buildscript/codegen.rs",
        "crates/beadhive/vendor/native-owned.json",
        "crates/beadhive/Cargo.toml",
        "crates/beadhive/uv-pin.json",
        "Cargo.toml",
        "Cargo.lock",
        "rust-toolchain.toml",
        "tests/oracle/native-owned.json",
        "uv.lock",
        # A harness module the replay does not import, and files nobody has attributed yet.
        "tests/harness/world.py",
        f"{_OPS}new_op.rs",
        f"{_SRC}native/new_shared.rs",
        f"{_SRC}new_module.rs",
        "crates/beadhive/tests/fixtures/new_fixture.py",
    ],
)
def test_an_unattributed_shim_build_or_harness_change_runs_every_parity_binary(path) -> None:
    selection = subset.select([path, "docs/x.md"])

    assert selection.unattributed == (path,)
    assert all(selection.runs(name) for name in PARITY)
    lines = subset.report(selection)
    for name in PARITY:
        line = next(line for line in lines if f" {name}:" in line)
        assert line.startswith(f"  + {name}: runs (unattributed shim/build/harness change: {path})")


def test_runtime_launch_and_the_lockfile_run_every_parity_binary() -> None:
    """The row the first version got wrong (it selected nothing): it now runs all four."""
    selection = subset.select([f"{_SRC}runtime/launch.rs", "Cargo.lock", "docs/x.md"])

    assert selection.unattributed == (f"{_SRC}runtime/launch.rs", "Cargo.lock")
    assert {name for name in PARITY if selection.runs(name)} == set(PARITY)


def test_an_attributed_path_beside_an_unattributed_one_still_runs_every_binary() -> None:
    selection = subset.select([f"{_OPS}work_show.rs", f"{_SRC}process.rs"])

    assert set(selection.chosen) == {"native_replay"}
    assert all(selection.runs(name) for name in PARITY)


def test_an_unlistable_change_runs_every_parity_binary() -> None:
    selection = subset.select(None, doubt="the change since abc could not be listed")

    assert all(selection.runs(name) for name in PARITY)
    assert any("could not be listed" in line for line in subset.report(selection))


def test_the_report_names_each_parity_binary_with_its_reason() -> None:
    lines = subset.report(subset.select([f"{_OPS}work_show.rs"]))

    replay = next(line for line in lines if "native_replay" in line)
    assert replay.startswith("  + native_replay: runs, touched by")
    assert f"{_OPS}work_show.rs ({_OPS}work_show.rs)" in replay
    bd = next(line for line in lines if "native_bd" in line)
    assert bd.startswith("  - native_bd: not run here")
    assert any("uv-download" in line for line in lines)


def _artifact(name, kind, *, test=True, exe=True, package="beadhive"):
    return json.dumps(
        {
            "reason": "compiler-artifact",
            "package_id": f"path+file:///repo/crates/{package}#0.1.0",
            "manifest_path": f"/repo/crates/{package}/Cargo.toml",
            "target": {"name": name, "kind": [kind]},
            "profile": {"test": test},
            "executable": f"/repo/target/debug/deps/{name}-0" if exe else None,
        }
    )


_BUILD = [
    "not json",
    json.dumps({"reason": "build-finished", "success": True}),
    _artifact("serde", "lib", test=False, exe=False, package="serde"),
    _artifact("bh", "bin", test=False),  # the bh binary itself: not a test
    _artifact("native_replay", "test"),
    _artifact("anticheat_gate", "test"),
    _artifact("bh", "bin"),
    _artifact("beadhive", "lib"),
    _artifact("native_config_write", "test"),
    _artifact("native_config_parity", "test"),
    _artifact("native_bd", "test"),
    _artifact("bd-api-v0-client-gen", "bin", package="bd-api-v0-client-gen"),
]


def test_parse_artifacts_keeps_test_executables_in_cargos_order() -> None:
    binaries = subset.parse_artifacts(_BUILD)

    assert [(b.package, b.kind, b.name) for b in binaries] == [
        ("bd-api-v0-client-gen", "bin", "bd-api-v0-client-gen"),
        ("beadhive", "lib", "beadhive"),
        ("beadhive", "bin", "bh"),
        ("beadhive", "test", "anticheat_gate"),
        ("beadhive", "test", "native_bd"),
        ("beadhive", "test", "native_config_parity"),
        ("beadhive", "test", "native_config_write"),
        ("beadhive", "test", "native_replay"),
    ]
    assert binaries[1].package_dir == "/repo/crates/beadhive"


def test_plan_skips_only_the_unchosen_parity_binaries() -> None:
    binaries = subset.parse_artifacts(_BUILD)
    run, problems = subset.plan(binaries, subset.select([f"{_OPS}work_show.rs"]))

    assert problems == []
    assert [b.name for b in run if b.kind == "test"] == ["anticheat_gate", "native_replay"]
    assert {b.name for b in run if b.kind != "test"} == {"bd-api-v0-client-gen", "beadhive", "bh"}


def test_a_parity_binary_the_build_lacks_fails_closed() -> None:
    lines = [line for line in _BUILD if "native_bd" not in line]
    _run, problems = subset.plan(subset.parse_artifacts(lines), subset.select([]))

    assert problems == [
        "parity binary 'native_bd' is not among the built test binaries: update "
        "scripts/rust-check-subset.py (a check that cannot run fails)"
    ]


def test_an_empty_build_fails_closed() -> None:
    _run, problems = subset.plan([], subset.select([]))
    assert "the build produced no test binary" in problems


class _World:
    def __init__(self, *, diff="", diff_rc=0, build_rc=0, red=()):
        self.diff, self.diff_rc, self.build_rc, self.red = diff, diff_rc, build_rc, set(red)
        self.ran: list[str] = []
        self.out: list[str] = []
        self.ticks = iter(float(n) for n in range(1000))

    def git(self, argv):
        assert argv[:3] == ["git", "diff", "--name-only"]
        return subprocess.CompletedProcess(argv, self.diff_rc, stdout=self.diff, stderr="")

    def build(self, argv):
        assert tuple(argv) == subset.BUILD
        return self.build_rc, list(_BUILD)

    def run_binary(self, binary):
        self.ran.append(binary.name)
        return 101 if binary.name in self.red else 0

    def main(self, argv=("base0",)):
        return subset.main(
            list(argv),
            git=self.git,
            build=self.build,
            run_binary=self.run_binary,
            clock=lambda: next(self.ticks),
            echo=self.out.append,
        )


def test_main_runs_the_chosen_binaries_and_reports_the_selection_first() -> None:
    world = _World(diff="crates/beadhive/src/native/ops/config_get.rs\n")

    assert world.main() == 0
    assert world.ran == [
        "bd-api-v0-client-gen",
        "beadhive",
        "bh",
        "anticheat_gate",
        "native_config_parity",
        "native_replay",
    ]
    assert world.out[0].startswith("rust check subset (bh-xx29pj)")
    assert "  ✓ beadhive::native_replay (1.0s)" in world.out


def test_main_stops_at_the_first_red_binary_with_its_exit() -> None:
    world = _World(diff="crates/beadhive/src/native/mod.rs\n", red={"native_bd"})

    assert world.main() == 101
    assert world.ran[-1] == "native_bd"
    assert "rust check subset: beadhive::native_bd failed (exit 101)" in world.out


def test_main_with_an_undiffable_base_runs_every_parity_binary() -> None:
    world = _World(diff_rc=128)

    assert world.main() == 0
    assert set(PARITY) <= set(world.ran)


def test_main_propagates_a_failed_build_and_runs_nothing() -> None:
    world = _World(build_rc=101)

    assert world.main() == 101
    assert world.ran == []


def test_main_requires_exactly_one_base() -> None:
    assert _World().main(argv=()) == 2


def test_every_parity_binary_and_literal_input_exists_in_this_repository() -> None:
    """The table cannot go stale silently: each parity binary is a real test file, and each
    input or inert entry that names one file names a tracked one."""
    for name, binary in subset.PARITY.items():
        assert (ROOT / "crates/beadhive/tests" / f"{name}.rs").is_file(), name
        for pattern in binary.inputs:
            if not any(char in pattern for char in "*?["):
                assert (ROOT / pattern).exists(), f"{name}: {pattern}"
    for pattern in subset.INERT:
        if not any(char in pattern for char in "*?["):
            assert (ROOT / pattern).exists(), f"INERT: {pattern}"


# --- coverage guards: a file the table does not know runs every parity binary -------------

_CRATE = ROOT / "crates/beadhive"
_SRC_DIR = _CRATE / "src"


def _files(*roots: Path) -> list[str]:
    found = []
    for root in roots:
        paths = [root] if root.is_file() else sorted(root.rglob("*"))
        found += [
            path.relative_to(ROOT).as_posix()
            for path in paths
            if path.is_file() and "__pycache__" not in path.parts
        ]
    assert found, roots
    return found


def _runs(path: str) -> frozenset[str]:
    """The parity binaries a change to ``path`` alone runs."""
    selection = subset.select([path])
    return frozenset(name for name in PARITY if selection.runs(name))


def test_every_crate_source_and_build_input_is_attributed_or_runs_every_parity_binary() -> None:
    """A new or moved file under the shim's source or its build cannot skip parity silently:
    each one is watched, and is attributed by the table, inert with a reason, or runs all four.
    Shim code outside the native operations and every build input runs all four."""
    shim = _files(
        _SRC_DIR,
        _CRATE / "build.rs",
        _CRATE / "buildscript",
        _CRATE / "vendor",
        _CRATE / "Cargo.toml",
    )
    for path in shim:
        assert subset.watched(path), path
        selection = subset.select([path])
        assert selection.chosen or selection.unattributed or subset.inert(path), path
        native = path.startswith(("crates/beadhive/src/native/", "crates/beadhive/src/catalog.rs"))
        if not native and not subset.inert(path):
            assert selection.unattributed == (path,), path


@pytest.mark.reads_repo(paths=["tests/**"])
def test_every_watched_test_file_is_attributed_inert_or_runs_every_parity_binary() -> None:
    for path in _files(_CRATE / "tests", ROOT / "tests/harness", ROOT / "tests/oracle"):
        assert subset.watched(path), path
        selection = subset.select([path])
        assert selection.chosen or selection.unattributed or subset.inert(path), path


_RUST_PATH = re.compile(r"\b(crate|super|self)((?:::\w+)*)(?:::\{([^}]*)\})?")


def _module_of(path: Path) -> list[str]:
    parts = list(path.relative_to(_SRC_DIR).with_suffix("").parts)
    if parts[-1] == "mod" or parts in (["lib"], ["main"]):
        parts = parts[:-1]
    return parts


def _module_file(parts: list[str]) -> Path:
    """The file defining the longest module prefix of ``parts`` (the rest are items)."""
    for end in range(len(parts), 0, -1):
        prefix = parts[:end]
        for candidate in (
            _SRC_DIR.joinpath(*prefix).with_suffix(".rs"),
            _SRC_DIR.joinpath(*prefix, "mod.rs"),
        ):
            if candidate.is_file():
                return candidate
    return _SRC_DIR / "lib.rs"


def _rust_uses(path: Path) -> set[Path]:
    """The crate files ``path`` names through ``crate::``, ``super::`` or ``self::`` paths
    (``use`` lines and inline paths alike; comments stripped)."""
    here = _module_of(path)
    code = "\n".join(line.split("//", 1)[0] for line in path.read_text().splitlines())
    used = set()
    for head, tail, brace in _RUST_PATH.findall(code):
        base = [] if head == "crate" else list(here)
        segments = [segment for segment in tail.split("::") if segment]
        if head == "super":
            base = base[:-1]
        while segments and segments[0] == "super":
            base, segments = base[:-1], segments[1:]
        items = [m.group(0) for x in brace.split(",") if (m := re.match(r"\w+", x.strip()))]
        chains = [segments + [item] for item in items if item != "self"] or [segments]
        used.update(_module_file(base + chain) for chain in chains)
    used.discard(path)
    return used


def test_the_rust_use_closure_never_narrows_a_parity_selection() -> None:
    """When shim file A uses file B, a change to B can move every answer a change to A can, so
    B must run at least A's parity binaries (ops/bd.rs uses beads_api, work_read and
    native::config, so each of those runs native_bd). Unattributed files run all four, which
    satisfies this trivially; the per-operation attribution is what it checks."""
    cfg_test = {path for path, why in subset.INERT.items() if why.startswith("#[cfg(test)]")}
    problems = []
    for source in sorted(_SRC_DIR.rglob("*.rs")):
        rel = source.relative_to(ROOT).as_posix()
        if rel in cfg_test:
            continue
        needs = _runs(rel)
        for used in sorted(_rust_uses(source)):
            used_rel = used.relative_to(ROOT).as_posix()
            if used_rel in cfg_test:
                continue  # only its #[cfg(test)] items name it
            assert not subset.inert(used_rel), f"{rel} uses inert {used_rel}"
            if not _runs(used_rel) >= needs:
                problems.append(f"{rel} -> {used_rel}: {sorted(needs - _runs(used_rel))}")
    assert problems == []
    # The scanner sees the uses the first version of the table missed.
    bd_uses = {p.relative_to(ROOT).as_posix() for p in _rust_uses(_SRC_DIR / "native/ops/bd.rs")}
    assert {f"{_OPS}beads_api.rs", f"{_OPS}work_read.rs", f"{_SRC}native/config/mod.rs"} <= bd_uses


def test_the_cfg_test_inert_modules_are_declared_under_cfg_test() -> None:
    for path, why in subset.INERT.items():
        if not why.startswith("#[cfg(test)]"):
            continue
        file = ROOT / path
        name = file.stem
        parent = file.parent / "mod.rs" if file.parent != _SRC_DIR else _SRC_DIR / "lib.rs"
        text = parent.read_text(encoding="utf-8")
        assert re.search(rf"#\[cfg\(test\)\]\s*mod {name};", text), path


def _harness_imports(path: Path) -> set[Path]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "harness":
                names = [alias.name for alias in node.names]
            elif node.module.startswith("harness."):
                names = [node.module.split(".")[1]]
        elif isinstance(node, ast.Import):
            names = [a.name.split(".")[1] for a in node.names if a.name.startswith("harness.")]
        found.update(ROOT / "tests/harness" / f"{name}.py" for name in names)
    return {path for path in found if path.is_file()}


def test_the_replay_harness_import_closure_selects_the_replay() -> None:
    """native_replay runs tests/harness/oracle_runner.py: every harness module it imports,
    directly or not, the package's __init__ and the isolation port's script run the replay."""
    runner = ROOT / "tests/harness/oracle_runner.py"
    assert "tests/harness/oracle_runner.py" in (_CRATE / "tests/native_replay.rs").read_text()
    closure, todo = set(), [runner]
    while todo:
        module = todo.pop()
        if module not in closure:
            closure.add(module)
            todo.extend(_harness_imports(module))
    assert ROOT / "tests/harness/isolation_port.py" in closure
    closure |= {ROOT / "tests/harness/__init__.py", ROOT / "scripts/isolation.py"}
    for module in sorted(closure):
        rel = module.relative_to(ROOT).as_posix()
        assert "native_replay" in _runs(rel), rel


def test_the_inert_fixtures_and_support_are_read_by_no_parity_binary() -> None:
    readers = [
        *(_CRATE / "tests" / f"{name}.rs" for name in PARITY),
        _CRATE / "tests/support/mod.rs",
        _CRATE / "tests/fixtures/config_parity.py",
    ]
    text = "\n".join(path.read_text(encoding="utf-8") for path in readers)
    for pattern in subset.INERT:
        if pattern.startswith("crates/beadhive/tests/fixtures/"):
            name = pattern.removeprefix("crates/beadhive/tests/fixtures/").split("/")[0]
            assert name not in text, pattern
    assert "bd_api_v0_support" not in text
    # Only the replay runs the Python harness: the other three never name it.
    others = [path for path in readers if path.name != "native_replay.rs"]
    assert not any("harness" in path.read_text(encoding="utf-8") for path in others)
    manifest = (_CRATE / "Cargo.toml").read_text(encoding="utf-8")
    assert not re.search(r"^bd-api-v0-client-gen\s*=", manifest, re.MULTILINE)


# --- the rust key's selectors and the parity inputs are one list (bh-ob7h48) --------------

#: The ``rust`` key's selectors as published before bh-ob7h48. The snapshot may still hold them
#: until the operator publishes ``KEY_SELECTORS``; drop this once it is regenerated.
_PUBLISHED_BEFORE = (
    "crates/*",
    "Cargo.toml",
    "Cargo.lock",
    "rust-toolchain.toml",
    "rustfmt*.toml",
    "deny.toml",
    ".cargo/*",
    ".mise.toml",
    "scripts/rust-*",
    "docs/schemas/wire/*",
)
#: One file of each kind a parity test reads and the old selectors missed.
_READ_BY_PARITY = (
    "src/beadhive/config.py",
    "src/beadhive/modules/config/contracts.py",
    "src/beadhive/bd_passthrough_cli.py",
    "src/beadhive/bd.py",
    "src/beadhive/cli_fastpath.py",
    "tests/harness/oracle_runner.py",
    "tests/harness/beads.py",
    "tests/oracle/native-owned.json",
    "scripts/isolation.py",
)
_SNAPSHOT = "docs/design/attest-catalog-snapshot-v1.json"


def _key_affected(path: str, selectors) -> bool:
    return any(subset.matches_path(path, pattern) for pattern in selectors)


@pytest.mark.parametrize("path", _READ_BY_PARITY)
def test_a_file_a_parity_test_reads_makes_the_rust_key_affected(path) -> None:
    assert (ROOT / path).is_file(), path
    assert not _key_affected(path, _PUBLISHED_BEFORE)  # the bug: an old result was reused
    assert _key_affected(path, subset.KEY_SELECTORS)


def test_a_python_change_outside_the_list_still_reuses_the_rust_result() -> None:
    for path in ("src/beadhive/work.py", "src/beadhive/worktree.py", "tests/harness/hive.py"):
        assert (ROOT / path).is_file(), path
        assert not _key_affected(path, subset.KEY_SELECTORS), path


def test_the_key_selects_every_parity_input_and_all_it_selected_before() -> None:
    for name, binary in subset.PARITY.items():
        for pattern in binary.inputs:
            # A pattern is a path to fnmatch: a selector covering the pattern covers its matches.
            assert _key_affected(pattern, subset.KEY_SELECTORS), f"{name}: {pattern}"
    for pattern in _PUBLISHED_BEFORE:
        assert _key_affected(pattern, subset.KEY_SELECTORS), pattern


@pytest.mark.reads_repo(paths=[_SNAPSHOT])
def test_the_published_rust_selectors_are_the_parity_inputs_or_await_publication() -> None:
    document = json.loads((ROOT / _SNAPSHOT).read_text(encoding="utf-8"))
    rust = next(key for key in document["attest"]["keys"] if key["name"] == "rust")
    published = tuple(rust["selectors"]["paths"].split())

    assert published in (subset.KEY_SELECTORS, _PUBLISHED_BEFORE), (
        "the rust key and scripts/rust-check-subset.py differ: the operator publishes "
        "KEY_SELECTORS, then scripts/generate_attest_catalog_snapshot.py --write"
    )


def test_the_justfile_subset_recipe_runs_this_script_with_its_base() -> None:
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    recipe = text.split("\ncheck-subset-rust base:\n", 1)[1].split("\n\n", 1)[0]

    assert 'uv run python scripts/rust-check-subset.py "{{base}}"' in recipe
    for leaf in ("just rust-fmt-check", "just bd-api-v0-client-check", "just rust-deny"):
        assert leaf in recipe
    # rust-lint's workspace pass, verbatim; its uv-download feature pass is the full key's.
    lint = (ROOT / "justfile").read_text(encoding="utf-8").split("\nrust-lint:\n", 1)[1]
    workspace_pass = "cargo clippy --workspace --all-targets -- -D warnings"
    assert workspace_pass in lint.split("\n\n", 1)[0]
    assert workspace_pass in recipe
    assert "--features uv-download" not in recipe
