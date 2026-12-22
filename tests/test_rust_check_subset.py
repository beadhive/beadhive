"""scripts/rust-check-subset.py: the rust key's check-phase test step (bh-xx29pj).

The parity selection by native operation or recording touched, the build's test binaries in
cargo's order, fail-closed on a stale table, and the run loop.  Every collaborator (git, cargo,
the test binaries, the clock) is a fake.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(
    paths=["scripts/rust-check-subset.py", "scripts/hermetic.sh", "justfile", "crates/beadhive/**"]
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


@pytest.mark.parametrize(
    ("changed", "chosen"),
    [
        # An operation's own source: its corpus replays; no other parity binary is concerned.
        (["crates/beadhive/src/native/ops/work_read.rs"], {"native_replay"}),
        (["crates/beadhive/src/native/ops/bd.rs"], {"native_replay", "native_bd"}),
        (["crates/beadhive/src/native/ops/bd/route.rs"], {"native_replay", "native_bd"}),
        (
            ["crates/beadhive/src/native/ops/config_set.rs"],
            {"native_replay", "native_config_write"},
        ),
        (
            ["crates/beadhive/src/native/ops/config_get.rs"],
            {"native_replay", "native_config_parity"},
        ),
        (
            ["crates/beadhive/src/native/config/yaml.rs"],
            {"native_replay", "native_config_write", "native_config_parity"},
        ),
        # Shared native code moves every parity answer.
        (["crates/beadhive/src/native/mod.rs"], set(PARITY)),
        (["crates/beadhive/src/catalog.rs"], set(PARITY)),
        # A recording, or the replay harness: the replay only.
        (["tests/oracle/corpus/work.ready/cases.json"], {"native_replay"}),
        (["tests/harness/oracle_runner.py"], {"native_replay"}),
        # A parity binary's own test file.
        (["crates/beadhive/tests/native_config_write.rs"], {"native_config_write"}),
        # The payload's side of config parity.
        (["src/beadhive/config_edit.py"], {"native_config_write", "native_config_parity"}),
        # Shim code outside the native operations, the lockfile, docs: no parity binary.
        (["crates/beadhive/src/runtime/launch.rs", "Cargo.lock", "docs/x.md"], set()),
        ([], set()),
    ],
)
def test_parity_binaries_are_chosen_by_native_operation_or_recording(changed, chosen) -> None:
    selection = subset.select(changed)

    assert set(selection.chosen) == chosen
    assert not selection.doubt


def test_an_unlistable_change_runs_every_parity_binary() -> None:
    selection = subset.select(None, doubt="the change since abc could not be listed")

    assert all(selection.runs(name) for name in PARITY)
    assert any("could not be listed" in line for line in subset.report(selection))


def test_the_report_names_each_parity_binary_with_its_reason() -> None:
    lines = subset.report(subset.select(["crates/beadhive/src/native/ops/work_read.rs"]))

    replay = next(line for line in lines if "native_replay" in line)
    assert replay.startswith("  + native_replay: runs, touched by")
    assert "crates/beadhive/src/native/ops/work_read.rs (crates/beadhive/src/native/*)" in replay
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
    run, problems = subset.plan(
        binaries, subset.select(["crates/beadhive/src/native/ops/work_read.rs"])
    )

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
    input that names one file names a tracked one."""
    for name, binary in subset.PARITY.items():
        assert (ROOT / "crates/beadhive/tests" / f"{name}.rs").is_file(), name
        for pattern in binary.inputs:
            if not any(char in pattern for char in "*?["):
                assert (ROOT / pattern).exists(), f"{name}: {pattern}"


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
