"""The ``rust`` attest key's repo side: recipe guard, leaf fan-out, sccache wiring, reservation."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from beadhive.validation_reservations import (
    DEFAULT_EXPECTED_SECONDS,
    resolve_reservation,
)

ROOT = Path(__file__).parents[1]
JUSTFILE = ROOT / "justfile"
RUST_ENV = ROOT / "scripts" / "rust-env.sh"
MIB = 1024 * 1024
LEAVES = ("rust-fmt-check", "rust-lint", "rust-test", "rust-deny")

needs_just = pytest.mark.skipif(shutil.which("just") is None, reason="just is not installed")
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")


def _just(cwd: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["just", "--justfile", str(JUSTFILE), "--working-directory", str(cwd), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def _fake_cargo_dir(tmp_path: Path, fail_on: str | None = None) -> tuple[Path, Path]:
    """A PATH dir whose ``cargo`` logs its argv and succeeds, or exits 1 when argv has *fail_on*."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "cargo.log"
    cargo = bin_dir / "cargo"
    failing = f'case " $* " in *" {fail_on} "*) exit 1;; esac\n' if fail_on else ""
    cargo.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{log}"\n{failing}')
    cargo.chmod(cargo.stat().st_mode | stat.S_IXUSR)
    return bin_dir, log


def _clean_env(path: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"RUSTC_WRAPPER", "CARGO_INCREMENTAL"}}
    env["PATH"] = path
    return env


@needs_just
@needs_bash
def test_attest_rust_passes_with_a_clear_line_without_a_workspace(tmp_path: Path) -> None:
    result = _just(tmp_path, "attest-rust", env=_clean_env(os.environ["PATH"]))

    assert result.returncode == 0, result.stderr
    assert "no Cargo workspace" in result.stdout + result.stderr


@needs_just
@needs_bash
def test_attest_rust_runs_the_four_leaves_in_a_throwaway_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "Cargo.toml").write_text("[workspace]\nmembers = []\n")
    # A real workspace root carries the justfile; the nested `just <leaf>` calls resolve from cwd.
    shutil.copy(JUSTFILE, workspace / "justfile")
    (workspace / "scripts").mkdir()
    shutil.copy(RUST_ENV, workspace / "scripts" / "rust-env.sh")
    (workspace / "rustfmt-nightly.toml").write_text('date = "2026-08-01"\n')
    bin_dir, log = _fake_cargo_dir(tmp_path)
    env = _clean_env(f"{bin_dir}:{os.environ['PATH']}")

    result = subprocess.run(
        ["just", "attest-rust"], cwd=workspace, capture_output=True, text=True, env=env, check=False
    )

    assert result.returncode == 0, result.stderr
    assert "no Cargo workspace" not in result.stdout + result.stderr
    invoked = log.read_text().splitlines()
    assert invoked == [
        "+nightly-2026-08-01 fmt --all -- --check",
        "clippy --workspace --all-targets -- -D warnings",
        "test --workspace",
        "deny check",
    ]


def _real_toolchain_gap() -> str | None:
    """Why the real ``rust-test`` leaf cannot run here (it needs only a working cargo)."""
    cargo = shutil.which("cargo")
    if cargo is None:
        return "cargo is not installed"
    probe = subprocess.run([cargo, "--version"], capture_output=True, text=True, check=False)
    if probe.returncode != 0:
        return "cargo has no usable default toolchain (rustup default not set)"
    return None


@needs_just
@needs_bash
def test_real_cargo_runs_test_leaf_in_a_throwaway_workspace(tmp_path: Path) -> None:
    gap = _real_toolchain_gap()
    if gap:
        pytest.skip(gap)
    (tmp_path / "Cargo.toml").write_text('[workspace]\nresolver = "2"\nmembers = ["m"]\n')
    (tmp_path / "m" / "src").mkdir(parents=True)
    (tmp_path / "m" / "Cargo.toml").write_text(
        '[package]\nname = "m"\nversion = "0.0.0"\nedition = "2021"\n'
    )
    (tmp_path / "m" / "src" / "lib.rs").write_text("pub fn one() -> u8 { 1 }\n")

    result = _just(tmp_path, "rust-test", env=_clean_env(os.environ["PATH"]))

    assert result.returncode == 0, result.stderr


def _wiring(path_dir: Path, **extra: str) -> dict[str, str | None]:
    """Source rust-env.sh under a PATH of only *path_dir* and report the resulting variables."""
    script = (
        f'. "{RUST_ENV}"\n'
        "for v in RUSTC_WRAPPER CARGO_INCREMENTAL CARGO_BUILD_JOBS SCCACHE_CACHE_SIZE\\\n"
        "  SCCACHE_BASEDIRS; do\n"
        '  if [ "${!v+set}" = set ]; then echo "$v=${!v}"; else echo "$v=<unset>"; fi\n'
        "done\n"
    )
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": str(path_dir), "HOME": str(path_dir), **extra},
        check=True,
    )
    pairs = (line.split("=", 1) for line in result.stdout.splitlines())
    return {k: (None if v == "<unset>" else v) for k, v in pairs}


@needs_bash
def test_rust_env_leaves_incremental_unset_without_a_wrapper(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    got = _wiring(empty)

    assert got["RUSTC_WRAPPER"] is None
    assert got["CARGO_INCREMENTAL"] is None  # unset, not an empty string (bh-app-6h0e)
    assert got["CARGO_BUILD_JOBS"] == "4"


@needs_bash
def test_rust_env_sets_incremental_zero_with_a_wrapper(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sccache = bin_dir / "sccache"
    sccache.write_text("#!/bin/sh\n")
    sccache.chmod(sccache.stat().st_mode | stat.S_IXUSR)

    got = _wiring(bin_dir)

    assert got["RUSTC_WRAPPER"] == str(sccache)
    assert got["CARGO_INCREMENTAL"] == "0"
    assert got["SCCACHE_CACHE_SIZE"] == "30G"


def test_rust_reservation_matches_the_key_spec() -> None:
    reservation = resolve_reservation("rust")

    assert (reservation.cpu_min, reservation.cpu_max) == (2, 4)
    assert reservation.memory_bytes == 2048 * MIB
    assert dict(reservation.pools) == {}
    assert DEFAULT_EXPECTED_SECONDS["rust"] == 20.0
    # CARGO_BUILD_JOBS is pinned to cpu_max so cargo cannot oversubscribe the grant.
    assert "${BH_GRANT_CPUS:-4}" in RUST_ENV.read_text()


def test_pants_build_files_carry_no_rust_attest_tag() -> None:
    build_text = "\n".join(path.read_text() for path in ROOT.rglob("BUILD"))
    assert "attest:rust" not in build_text


@needs_bash
def test_rust_env_unsets_inherited_empty_variables(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    got = _wiring(empty, CARGO_INCREMENTAL="", RUSTC_WRAPPER="")

    assert got["CARGO_INCREMENTAL"] is None
    assert got["RUSTC_WRAPPER"] is None


@needs_bash
def test_rust_env_honours_the_grant_and_an_inherited_basedirs(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sccache = bin_dir / "sccache"
    sccache.write_text("#!/bin/sh\n")
    sccache.chmod(sccache.stat().st_mode | stat.S_IXUSR)

    granted = _wiring(bin_dir, BH_GRANT_CPUS="3", SCCACHE_BASEDIRS="/keep/me")
    explicit = _wiring(bin_dir, BH_GRANT_CPUS="3", CARGO_BUILD_JOBS="7")

    assert granted["CARGO_BUILD_JOBS"] == "3"
    assert granted["SCCACHE_BASEDIRS"] == "/keep/me"
    assert explicit["CARGO_BUILD_JOBS"] == "7"
