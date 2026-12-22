"""The ``rust`` attest key's repo side: recipe guard, leaf fan-out, sccache wiring, reservation."""

from __future__ import annotations

import os
import pwd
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
LEAVES = ("rust-fmt-check", "rust-lint", "rust-test", "bd-api-v0-client-check", "rust-deny")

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


@pytest.mark.reads_repo(paths=["**"])
@needs_just
@needs_bash
def test_attest_rust_passes_with_a_clear_line_without_a_workspace(tmp_path: Path) -> None:
    result = _just(tmp_path, "attest-rust", env=_clean_env(os.environ["PATH"]))

    assert result.returncode == 0, result.stderr
    assert "no Cargo workspace" in result.stdout + result.stderr


@pytest.mark.reads_repo(paths=["justfile", "scripts/rust-env.sh"])
@needs_just
@needs_bash
def test_attest_rust_runs_the_five_leaves_in_a_throwaway_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "Cargo.toml").write_text("[workspace]\nmembers = []\n")
    # A real workspace root carries the justfile; the nested `just <leaf>` calls resolve from cwd.
    shutil.copy(JUSTFILE, workspace / "justfile")
    (workspace / "scripts").mkdir()
    shutil.copy(RUST_ENV, workspace / "scripts" / "rust-env.sh")
    (workspace / "rustfmt-nightly.toml").write_text('date = "2026-08-01"\n')
    bin_dir, log = _fake_cargo_dir(tmp_path)
    # rust-deny calls cargo-deny directly (not `cargo deny`), so the fake logs under the same
    # "deny" prefix; a `mise` that knows nothing keeps the lookup on the fake, not a real pin.
    _executable(bin_dir / "cargo-deny", f'echo "deny $*" >> "{log}"\n')
    _executable(bin_dir / "mise", "exit 1\n")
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
        "run --locked -q -p bd-api-v0-client-gen",
        "deny --version",
        "deny check",
    ]


def _account_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _real_cargo_env(scratch: Path) -> tuple[dict[str, str] | None, str]:
    """An environment that runs the real cargo the Rust recipes would, or ``None`` and why not.

    The lookup mirrors scripts/rust-env.sh: PATH, then rustup's proxy directory
    (``${CARGO_HOME:-~/.cargo}/bin``), which agent shells and bh verify checkouts often lack. Two
    HOME redirects hide ``~`` from a plain ``Path.home()``: the stateful fixtures point ``$HOME`` at
    a per-test directory on an unfenced run, and inside scripts/hermetic.sh ``$HOME`` is a fresh
    tmpfs that re-binds only rustup's home and that proxy directory, read-only. So ``~`` here is
    the account's home from the password database, which neither redirect changes, and
    RUSTUP_HOME is passed explicitly: left to follow the redirected ``$HOME``, rustup would find no
    toolchain and try to download one.
    """
    cargo = shutil.which("cargo")
    if cargo is None:
        cargo_home = Path(os.environ.get("CARGO_HOME") or _account_home() / ".cargo")
        proxy = cargo_home / "bin" / "cargo"
        if not os.access(proxy, os.X_OK):
            return None, (
                f"no cargo on PATH or at {proxy} (under scripts/hermetic.sh, $HOME is a tmpfs: "
                "only an installed rustup home and its proxy directory are re-bound)"
            )
        cargo = str(proxy)
    env = _clean_env(f"{Path(cargo).parent}:{os.environ['PATH']}")
    env.setdefault("RUSTUP_HOME", str(_account_home() / ".rustup"))
    env["RUSTUP_AUTO_INSTALL"] = "0"  # never download a toolchain from a test
    # cargo's own state (registry, global cache) goes to scratch, never the real CARGO_HOME.
    env["CARGO_HOME"] = str(scratch / "cargo-home")
    env["CARGO_TARGET_DIR"] = str(scratch / "target")
    # Opt out of sccache: an unfenced run must not attach to the user's long-lived server. A
    # pass-through wrapper resolves first in rust-env.sh, so no sccache is looked up at all.
    wrapper = scratch / "bin" / "no-sccache"
    _executable(wrapper, 'exec "$@"\n')
    env["RUSTC_WRAPPER"] = str(wrapper)
    probe = subprocess.run(
        [cargo, "--version"], cwd=scratch, env=env, capture_output=True, text=True, check=False
    )
    if probe.returncode != 0:
        return None, f"{cargo} has no usable default toolchain: {probe.stderr.strip()}"
    return env, ""


@pytest.mark.reads_repo(paths=["**"])
@needs_just
@needs_bash
def test_real_cargo_runs_test_leaf_in_a_throwaway_workspace(tmp_path: Path) -> None:
    env, gap = _real_cargo_env(tmp_path)
    if env is None:
        pytest.skip(gap)
    (tmp_path / "Cargo.toml").write_text('[workspace]\nresolver = "2"\nmembers = ["m"]\n')
    (tmp_path / "m" / "src").mkdir(parents=True)
    (tmp_path / "m" / "Cargo.toml").write_text(
        '[package]\nname = "m"\nversion = "0.0.0"\nedition = "2021"\n'
    )
    (tmp_path / "m" / "src" / "lib.rs").write_text("pub fn one() -> u8 { 1 }\n")

    result = _just(tmp_path, "rust-test", env=env)

    assert result.returncode == 0, result.stderr


WIRED = (
    "RUSTC_WRAPPER",
    "CARGO_INCREMENTAL",
    "CARGO_BUILD_JOBS",
    "SCCACHE_CACHE_SIZE",
    "SCCACHE_BASEDIRS",
    "SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS",
    "CARGO_TARGET_DIR",
    "PATH",
)


def _wiring(path_dir: Path, cwd: Path | None = None, **extra: str) -> dict[str, str | None]:
    """Source rust-env.sh under a PATH of only *path_dir* and report the resulting variables."""
    script = (
        f'. "{RUST_ENV}"\n'
        f"for v in {' '.join(WIRED)}; do\n"
        '  if [ "${!v+set}" = set ]; then echo "$v=${!v}"; else echo "$v=<unset>"; fi\n'
        "done\n"
    )
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, "-c", script],
        capture_output=True,
        text=True,
        cwd=cwd,
        env={"PATH": str(path_dir), "HOME": str(path_dir), **extra},
        check=True,
    )
    pairs = (line.split("=", 1) for line in result.stdout.splitlines())
    return {k: (None if v == "<unset>" else v) for k, v in pairs}


def _executable(path: Path, body: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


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
    inherited = _wiring(bin_dir, BH_GRANT_CPUS="3", CARGO_BUILD_JOBS="7")
    manual = _wiring(bin_dir, CARGO_BUILD_JOBS="7")

    assert granted["CARGO_BUILD_JOBS"] == "3"
    assert granted["SCCACHE_BASEDIRS"] == "/keep/me"
    assert granted["SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS"] == "CARGO_MANIFEST_DIR,CARGO_MANIFEST_PATH"
    assert granted["SCCACHE_CACHE_SIZE"] == "30G"
    overridden = _wiring(bin_dir, SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS="X", SCCACHE_CACHE_SIZE="2G")
    assert overridden["SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS"] == "X"
    assert overridden["SCCACHE_CACHE_SIZE"] == "2G"
    # The grant comes first: a shell's own CARGO_BUILD_JOBS cannot oversubscribe it.
    assert inherited["CARGO_BUILD_JOBS"] == "3"
    # With no grant (a manual run), an inherited value still applies.
    assert manual["CARGO_BUILD_JOBS"] == "7"


@needs_bash
def test_rust_env_finds_rustups_cargo_and_mises_cargo_deny_off_path(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    cargo_home = tmp_path / "cargo-home"
    _executable(cargo_home / "bin" / "cargo")
    deny = _executable(tmp_path / "deny-bin" / "cargo-deny")
    _executable(
        empty / "mise",
        f'[ "$1 $2" = "which cargo-deny" ] && echo "{deny}" && exit 0\nexit 1\n',
    )

    got = _wiring(empty, CARGO_HOME=str(cargo_home))

    assert got["PATH"] == f"{deny.parent}:{cargo_home / 'bin'}:{empty}"


@needs_bash
def test_rust_env_prefers_the_mise_pinned_cargo_deny_over_an_older_one_on_path(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    _executable(bin_dir / "cargo")
    _executable(bin_dir / "cargo-deny", 'echo "cargo-deny 0.20.2"\n')  # an older `cargo install`
    pinned = _executable(tmp_path / "pinned" / "cargo-deny", 'echo "cargo-deny 0.22.2"\n')
    _executable(
        bin_dir / "mise",
        f'[ "$1 $2" = "which cargo-deny" ] && echo "{pinned}" && exit 0\nexit 1\n',
    )
    script = f'. "{RUST_ENV}"\ncargo-deny --version\n'
    bash = shutil.which("bash")
    assert bash

    result = subprocess.run(
        [bash, "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": str(bin_dir), "HOME": str(bin_dir)},
        check=True,
    )

    assert result.stdout.strip() == "cargo-deny 0.22.2"


@needs_bash
def test_rust_env_leaves_path_alone_when_cargo_and_cargo_deny_resolve(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    _executable(bin_dir / "cargo")
    _executable(bin_dir / "cargo-deny")
    _executable(tmp_path / "cargo-home" / "bin" / "cargo")

    got = _wiring(bin_dir, CARGO_HOME=str(tmp_path / "cargo-home"))

    assert got["PATH"] == str(bin_dir)


def _djb2(text: str) -> str:
    value = 5381
    for char in text:
        value = (value * 33 + ord(char)) & 0xFFFFFFFF
    return f"{value:08x}"


@needs_bash
def test_rust_env_target_names_differ_for_paths_that_flatten_alike(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    _executable(bin_dir / "stat", "echo tmpfs\n")
    (tmp_path / "a_b").mkdir()
    (tmp_path / "a" / "b").mkdir(parents=True)
    base = str(tmp_path / "targets")

    flat = _wiring(bin_dir, cwd=(tmp_path / "a_b").resolve(), BH_CARGO_TARGET_BASE=base)
    nested = _wiring(bin_dir, cwd=(tmp_path / "a" / "b").resolve(), BH_CARGO_TARGET_BASE=base)

    assert flat["CARGO_TARGET_DIR"] != nested["CARGO_TARGET_DIR"]


@needs_bash
def test_rust_env_moves_target_off_a_memory_backed_root(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    # A fake GNU statfs that reports tmpfs for the checkout only; the base it chooses is disk.
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    checkout = checkout.resolve()  # rust-env.sh judges `pwd -P`
    _executable(
        bin_dir / "stat",
        f'for a in "$@"; do last="$a"; done\n'
        f'[ "$last" = "{checkout}" ] && echo tmpfs || echo ext2/ext3\n',
    )
    base = tmp_path / "targets"

    moved = _wiring(bin_dir, cwd=checkout, BH_CARGO_TARGET_BASE=str(base))
    kept = _wiring(bin_dir, cwd=checkout, CARGO_TARGET_DIR="/keep/target")
    on_disk = _wiring(bin_dir, cwd=tmp_path, BH_CARGO_TARGET_BASE=str(base))

    assert moved["CARGO_TARGET_DIR"] == (
        f"{base}/{str(checkout).replace('/', '_')}-{_djb2(str(checkout))}"
    )
    assert kept["CARGO_TARGET_DIR"] == "/keep/target"
    assert on_disk["CARGO_TARGET_DIR"] is None


@pytest.mark.reads_repo(paths=["scripts/sccache-pin.sh"])
@needs_bash
def test_sccache_pin_writes_the_cap_once_and_never_rewrites_a_file(tmp_path: Path) -> None:
    """bh-rn5oyv: the config pin gives a server started outside rust-env.sh the 30G cap."""
    script = Path(__file__).resolve().parent.parent / "scripts" / "sccache-pin.sh"
    conf = tmp_path / "cfg" / "sccache" / "config.toml"
    env = {"PATH": os.environ["PATH"], "SCCACHE_CONF": str(conf)}

    def run() -> str:
        done = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, check=True
        )
        return done.stdout

    assert "wrote" in run()
    assert conf.read_text() == "[cache.disk]\nsize = 32212254720\n"  # 30 GiB
    assert "already pins a size" in run()
    conf.write_text("[cache.disk]\nsize = 1\n")
    run()
    assert conf.read_text() == "[cache.disk]\nsize = 1\n"
    conf.write_text('basedirs = ["/x"]\n')
    assert "[cache.disk]" in run()
    assert conf.read_text() == 'basedirs = ["/x"]\n'
