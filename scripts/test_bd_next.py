#!/usr/bin/env python3
"""The bd NEXT test lane (bh-2jtgy2): the real-bd tests against a pinned TEST bd, never the pin.

``just test-bd-next`` runs this. Production stays on ``[tools.bd]`` (flake.nix); the test binary is
``[tools.bd-test]`` in scripts/toolchain.toml, installed into its OWN prefix, never on PATH::

    python3 scripts/install_toolchain.py --tool bd-test --prefix ~/.local/lib/beadhive
    # -> ~/.local/lib/beadhive/bd-test-<version>/bd  (or pass --install to this script)

Two halves:

* **Host** (default): resolve the test binary (``BH_TEST_BD``, else the default install path above,
  ``BH_TEST_BD_PREFIX`` overriding ``~/.local/lib/beadhive``), record its sha256, require that
  ``bd --version`` names the pinned test version (run from an empty directory, never a hive
  checkout), then run each suite in the isolation fence (``scripts/isolate --profile gate``) with
  ``BH_TEST_BD`` exported. Everything is tee'd to ``build/test-bd-next/<stamp>/run.log``, with one
  JUnit file per pytest group beside it.
* **Inside** (``--inside SUITE``, only under the fence): refuse to run unless
  ``BH_HERMETIC_FENCE=1``; prove the live stores are out of reach (the shared Dolt port refuses on
  loopback, the shared server's data dir is not writable); put the test ``bd`` first on PATH and
  print ``bd --version`` again from inside; then run the suite on FRESH stores only. Every store
  is created under the fence's private ``TMPDIR`` (``bd init --server``) and every process this
  starts is stopped by its pid.

Suites (``--suite``, repeatable; default all three):

* ``real-service``: every ``real_service`` test (the beads-client package, beadhive-core and the
  root ones) with each opt-in switched on, against a fresh store with one supervised ``bd serve``
  (``BEADS_SERVICE_DIR``) and one token-authenticated ``bd serve`` (a planted dummy token).
* ``integration``: the integration tests that drive real ``bd``: :data:`INTEGRATION_CORE` plus the
  beadhive-bd-cli package; ``--integration-scope all`` runs the whole ``-m integration`` lane.
* ``fence-canary``: ``-m fence_canary`` (what ``just fence-canary`` runs), with the test version
  added to ``BH_FENCE_CANARY_BD_RANGE`` for this run only; the default range is not edited.

``--rust`` (opt-in, ``real-service`` only) adds the Rust session layer's real-service tests
(``crates/beadhive/tests/bd_api_v0_real_service.rs``, bh-gqvpkq) against the same fresh store. The
host half builds that test binary with cargo (``scripts/rust-env.sh``) and copies it into the run's
log directory, which the fence can see; the inside half runs it with ``--ignored``.
``--rust-only`` runs that group alone, without the pytest groups (``just test-bd-next-rust``).

Use ``TMPDIR`` on a disk, never RAM: the fence's scratch root is created under it.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "scripts" / "toolchain.toml"
TOOL = "bd-test"
DEFAULT_PREFIX_PARENT = Path.home() / ".local" / "lib" / "beadhive"
SUITES = ("real-service", "integration", "fence-canary")
#: The shared Dolt server's data dir and port on the factory: both must be out of reach inside.
LIVE_DATA_DIRS = ("/data/bees/beads/shared-server",)
LIVE_PORTS_ENV = "BH_TEST_BD_LIVE_PORTS"
DEFAULT_LIVE_PORTS = "3308"
#: bd 1.4 migrates a store one-way, without asking, where either consent variable is set.
MIGRATE_CONSENT_ENV = ("BD_ALLOW_MIGRATE", "BD_ALLOW_REMOTE_MIGRATE")
SHARED_SERVER_ENV = (
    "BEADS_DOLT_SHARED_SERVER",
    "BEADS_SHARED_SERVER_DIR",
    "BEADS_DOLT_SERVER_PORT",
)
WORKERS_CAP = 4
#: The Rust real-service test binaries the host half built, ``os.pathsep``-separated (bh-gqvpkq).
RUST_TESTS_ENV = "BH_TEST_BD_RUST_TESTS"
#: The cargo test target the ``--rust`` group builds and runs.
RUST_PACKAGE = "beadhive"
RUST_TEST = "bd_api_v0_real_service"

#: Root integration tests whose subject is real ``bd`` (stores, claims, gates, serve, merge).
INTEGRATION_CORE = (
    "tests/test_runtime_conformance.py",
    "tests/test_seat_manager_conformance.py",
    "tests/test_bd_branch_merge_int.py",
    "tests/test_work_local_lock_int.py",
    "tests/test_work_readiness_int.py",
    "tests/test_work_container_refresh_int.py",
    "tests/test_intake_bead_store_int.py",
    "tests/test_backfill_bd_int.py",
    "tests/test_dolt_health_int.py",
    "tests/test_onboard_server_mode_int.py",
    "tests/test_replica_bootstrap_refusal_contract.py",
    "tests/test_github_checkpoint_repro_int.py",
    "tests/test_open_shared_gates_int.py",
    "tests/test_bd_repo_sync_additive.py",
    "tests/test_bd_read_wake_int.py",
    "tests/test_bd_floor_real_store_int.py",
)
#: The opt-in switches of the self-provisioning ``real_service`` tests.
SCRATCH_OPT_INS = (
    "BEADS_DISPATCH_SCRATCH",
    "BEADS_EPIC_CLAIM_SCRATCH",
    "BEADS_INTAKE_SCRATCH",
    "BEADS_LIFECYCLE_SCRATCH",
    "BEADS_PLANNING_SCRATCH",
    "BEADS_QUEUE_SCRATCH",
    "BEADS_READS_SCRATCH",
    "BEADS_ROUTING_SCRATCH",
)


class LaneError(Exception):
    """The lane cannot run as asked (named on stderr, exit 2)."""


# ---- the test binary --------------------------------------------------------------------------


def manifest_tool(name: str = TOOL, manifest: Path = MANIFEST) -> dict:
    with manifest.open("rb") as handle:
        return tomllib.load(handle)["tools"][name]


def arch() -> str:
    machine = platform.machine()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)


def default_binary(tool: Mapping, environ: Mapping[str, str]) -> Path:
    parent = Path(environ.get("BH_TEST_BD_PREFIX") or DEFAULT_PREFIX_PARENT)
    return parent / tool["own_prefix"] / "bd"


def resolve_binary(tool: Mapping, environ: Mapping[str, str]) -> Path:
    raw = environ.get("BH_TEST_BD")
    path = Path(raw) if raw else default_binary(tool, environ)
    if not path.is_absolute():
        raise LaneError(f"BH_TEST_BD={raw!r} is not an absolute path")
    if not (path.is_file() and os.access(path, os.X_OK)):
        raise LaneError(
            f"no test bd at {path}; install it with\n"
            f"  python3 scripts/install_toolchain.py --tool {TOOL} --prefix {path.parent.parent}\n"
            "or pass --install"
        )
    return path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def bd_version(binary: Path | str) -> str:
    """``bd --version`` run from an empty directory (never a hive checkout)."""
    with tempfile.TemporaryDirectory(prefix="bd-next-version-") as empty:
        done = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, cwd=empty, check=False
        )
    return (done.stdout + done.stderr).strip()


def version_matches(text: str, version: str) -> bool:
    import re

    return re.search(rf"(?<![\d.]){re.escape(version)}(?!\d|\.\d)", text) is not None


# ---- host half --------------------------------------------------------------------------------


def inside_command(
    suite: str, args: argparse.Namespace, log_dir: Path, expect_version: str
) -> list[str]:
    return [
        str(ROOT / "scripts" / "isolate"),
        "--profile",
        "gate",
        "--",
        "uv",
        "run",
        "--no-sync",
        "python",
        str(ROOT / "scripts" / "test_bd_next.py"),
        "--inside",
        suite,
        "--workers",
        str(args.workers),
        "--integration-scope",
        args.integration_scope,
        "--log-dir",
        str(log_dir),
        "--expect-version",
        expect_version,
        *(["--rust-only"] if args.rust_only else []),
    ]


def select_binary(args: argparse.Namespace, environ: Mapping[str, str]) -> tuple[Path, str]:
    """``(binary, pinned version)``: the TEST bd, or with ``--against production`` the bd on PATH
    (the control run: the same suites on the pin, to tell a 1.4.x change from a test problem)."""
    if args.against == "production":
        production = shutil.which("bd", path=environ.get("PATH"))
        if production is None:
            raise LaneError("--against production: no bd on PATH")
        return Path(production), manifest_tool("bd")["version"]
    tool = manifest_tool()
    binary = resolve_binary(tool, environ)
    production = shutil.which("bd", path=environ.get("PATH"))
    if production is not None and Path(production).resolve() == binary.resolve():
        raise LaneError(f"the test bd {binary} is the bd on PATH; it must live in its own prefix")
    return binary, tool["version"]


def rust_build_command(root: Path = ROOT) -> list[str]:
    """Build (never run) the Rust real-service test binary; cargo prints its path as JSON."""
    cargo = (
        f". {root / 'scripts' / 'rust-env.sh'} && cargo test --locked -p {RUST_PACKAGE} "
        f"--test {RUST_TEST} --no-run --message-format=json-render-diagnostics"
    )
    return ["bash", "-c", cargo]


def rust_test_executables(messages: str) -> list[Path]:
    """The ``--test bd_api_v0_real_service`` executables named in cargo's JSON messages."""
    found = []
    for line in messages.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or message.get("reason") != "compiler-artifact":
            continue
        target = message.get("target") or {}
        if target.get("name") == RUST_TEST and message.get("executable"):
            found.append(Path(message["executable"]))
    return found


def build_rust_tests(log_dir: Path, say: Callable[[str], None]) -> Path:
    """Build the Rust real-service test binary on the host and copy it under ``log_dir`` (inside
    the checkout, so the fence sees it; a target dir in ``$HOME`` is hidden behind its tmpfs)."""
    say(f"test-bd-next: [rust] {' '.join(rust_build_command())}")
    built = subprocess.run(
        rust_build_command(), cwd=ROOT, capture_output=True, text=True, check=False
    )
    if built.returncode != 0:
        sys.stderr.write(built.stderr)
        raise LaneError(f"building the Rust real-service tests failed (rc={built.returncode})")
    executables = rust_test_executables(built.stdout)
    if len(executables) != 1:
        raise LaneError(f"expected one {RUST_TEST} test executable from cargo, got {executables}")
    copy = log_dir / "rust" / RUST_TEST
    copy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(executables[0], copy)
    say(f"test-bd-next: [rust] test binary {copy} (sha256 {sha256(copy)})")
    return copy


def run_host(args: argparse.Namespace) -> int:
    consent = [name for name in MIGRATE_CONSENT_ENV if os.environ.get(name)]
    if consent:
        raise LaneError(f"unset {', '.join(consent)} first: bd 1.4 would migrate without asking")
    tool = manifest_tool()
    if args.install and args.against == "test":
        binary = default_binary(tool, os.environ)
        if not binary.is_file():
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "install_toolchain.py"),
                    "--tool",
                    TOOL,
                    "--prefix",
                    str(binary.parent.parent),
                ],
                check=True,
                cwd=binary.parent.parent if binary.parent.parent.is_dir() else None,
            )
    binary, version = select_binary(args, os.environ)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    log_dir = Path(args.log_dir) if args.log_dir else ROOT / "build" / "test-bd-next" / stamp
    log_dir.mkdir(parents=True, exist_ok=True)
    log = (log_dir / "run.log").open("a", encoding="utf-8")

    def say(line: str) -> None:
        print(line, flush=True)
        log.write(line + "\n")
        log.flush()

    version_line = bd_version(binary)
    say(f"test-bd-next: against {args.against}: binary {binary} -> {binary.resolve()}")
    say(f"test-bd-next: bd --version: {version_line}")
    say(f"test-bd-next: binary sha256 {sha256(binary)}")
    if not version_matches(version_line, version):
        raise LaneError(f"{binary} is not bd {version}: {version_line!r}")
    if args.against == "test":
        # The manifest pins the ARCHIVE digest; the binary was extracted from that verified
        # archive. Both are recorded so a later run can be compared byte for byte.
        archive = tool["platforms"].get(f"linux-{arch()}", {}).get("sha256")
        say(f"test-bd-next: archive sha256 (manifest) {archive}")
        say(f"test-bd-next: production bd on PATH (not used): {shutil.which('bd')}")

    env = {**os.environ, "BH_TEST_BD": str(binary)}
    env.pop(RUST_TESTS_ENV, None)
    if args.rust:
        env[RUST_TESTS_ENV] = str(build_rust_tests(log_dir, say))
    results: dict[str, int] = {}
    for suite in args.suite or SUITES:
        command = inside_command(suite, args, log_dir, version)
        say(f"test-bd-next: [{suite}] {' '.join(command)}")
        started = time.monotonic()
        proc = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            log.write(line)
            log.flush()
        results[suite] = proc.wait()
        say(f"test-bd-next: [{suite}] rc={results[suite]} in {time.monotonic() - started:.0f}s")
    for suite, rc in results.items():
        say(f"test-bd-next: summary {suite}: {'PASS' if rc == 0 else f'FAIL (rc={rc})'}")
    say(f"test-bd-next: log dir {log_dir}")
    log.close()
    return 0 if all(rc == 0 for rc in results.values()) else 1


# ---- inside half ------------------------------------------------------------------------------


def live_ports(environ: Mapping[str, str]) -> list[int]:
    raw = environ.get(LIVE_PORTS_ENV, DEFAULT_LIVE_PORTS)
    return [int(port) for port in raw.replace(",", " ").split() if port]


def port_refuses(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(2)
        return probe.connect_ex(("127.0.0.1", port)) != 0


def isolation_problems(environ: Mapping[str, str]) -> list[str]:
    """Why this process could reach a live store; empty when it cannot."""
    problems = []
    if environ.get("BH_HERMETIC_FENCE") != "1":
        problems.append("not inside the isolation fence (BH_HERMETIC_FENCE != 1)")
    for port in live_ports(environ):
        if not port_refuses(port):
            problems.append(f"127.0.0.1:{port} (a live Dolt server port) accepts connections")
    for name in MIGRATE_CONSENT_ENV:
        if environ.get(name):
            problems.append(f"{name} is set (bd 1.4 would migrate a store without asking)")
    for directory in LIVE_DATA_DIRS:
        if os.path.exists(directory) and os.access(directory, os.W_OK):
            problems.append(f"{directory} (live shared-server data) is writable")
    return problems


def own_store_env(environ: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in environ.items() if k not in SHARED_SERVER_ENV}


def free_port() -> int:
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


def stop_pid(pid: int, polls: int = 50) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
        for _ in range(polls):
            time.sleep(0.1)
            os.kill(pid, 0)
        os.kill(pid, signal.SIGKILL)


def reap_store(store: Path) -> None:
    """Stop the store's own dolt sql-server and bd proxy, by the pids their files record."""
    beads = store / ".beads"
    for pid_file, is_json in (
        (beads / "dolt-server.pid", False),
        (beads / "dolt" / "proxy.pid", True),
    ):
        with contextlib.suppress(OSError, ValueError, KeyError, json.JSONDecodeError):
            text = pid_file.read_text().strip()
            stop_pid(int(json.loads(text)["pid"]) if is_json else int(text))


@contextlib.contextmanager
def fresh_service_store(scratch: Path) -> Iterator[dict[str, str]]:
    """A fresh ``bd init --server`` store with two ``bd serve`` processes: the supervised one
    (``beadhive_beads_client.service.start``: endpoint record, minted bearer token, both under the
    scratch dir) and a plain loopback one with no token. Yields the environment the beads-client
    and review ``real_service`` tests read; the token goes into that environment only."""
    from beadhive_beads_client import service as beads_service

    store = scratch / "store"
    store.mkdir(parents=True)
    env = own_store_env(os.environ)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=store, check=True, env=env)
    subprocess.run(
        ["bd", "init", "--server", "--prefix", "bdn", "--non-interactive"],
        cwd=store,
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    plain_proc: subprocess.Popen | None = None
    spec = started = None
    try:
        context = json.loads(
            subprocess.run(
                ["bd", "context", "--json"],
                cwd=store,
                check=True,
                env=env,
                capture_output=True,
                text=True,
            ).stdout
        )
        spec = beads_service.ServiceSpec(
            workspace=f"test-bd-next:{store}",
            repo_root=store,
            project_id=context["project_id"],
            database=context["database"],
            bd_executable=Path(shutil.which("bd") or "bd").resolve(),
            paths=beads_service.ServicePaths(scratch / "beads-serve"),
            start_command="scripts/test_bd_next.py",
        )
        saved = {k: os.environ.pop(k) for k in SHARED_SERVER_ENV if k in os.environ}
        try:
            started = beads_service.start(spec)
        finally:
            os.environ.update(saved)
        plain_port = free_port()
        plain_proc = subprocess.Popen(
            ["bd", "serve", "--addr", f"127.0.0.1:{plain_port}"],
            cwd=store,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(300):
            if not port_refuses(plain_port):
                break
            time.sleep(0.1)
        print(f"test-bd-next: fresh store {store} (project {context['project_id']})", flush=True)
        yield {
            "BEADS_V13_URL": f"http://127.0.0.1:{plain_port}",
            "BEADS_V13_AUTH_URL": started.record.url,
            "BEADS_V13_AUTH_TOKEN": spec.paths.token.read_text().strip(),
            "BEADS_V13_PROJECT_ID": context["project_id"],
            "BEADS_V13_DATABASE": context["database"],
            "BEADS_V13_WORKSPACE": str(store),
            "BEADS_SERVICE_DIR": str(scratch / "beads-serve"),
        }
    finally:
        if plain_proc is not None:
            plain_proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                plain_proc.wait(timeout=10)
            if plain_proc.poll() is None:
                plain_proc.kill()
                plain_proc.wait()
        if spec is not None:
            with contextlib.suppress(OSError, beads_service.ServiceError):
                beads_service.stop(spec)
        if started is not None and started.process is not None:  # collect the exit we spawned
            with contextlib.suppress(subprocess.TimeoutExpired):
                started.process.wait(timeout=30)
            if started.process.poll() is None:
                started.process.kill()
                started.process.wait()
        reap_store(store)


def pytest_groups(suite: str, scope: str) -> list[tuple[str, list[str]]]:
    """``(name, pytest args)`` per group; packages run in their own pytest process."""
    if suite == "real-service":
        return [
            (
                "real-service-beads-client",
                ["packages/beadhive-beads-client/tests", "-m", "real_service"],
            ),
            ("real-service-core", ["packages/beadhive-core/tests", "-m", "real_service"]),
            ("real-service-root", ["tests", "-m", "real_service"]),
        ]
    if suite == "integration":
        root = (
            ["tests", "-m", "integration"]
            if scope == "all"
            else [*INTEGRATION_CORE, "-m", "integration"]
        )
        return [
            ("integration-root", root),
            ("integration-bd-cli", ["packages/beadhive-bd-cli/tests"]),
        ]
    if suite == "fence-canary":
        return [
            (
                "fence-canary",
                ["tests", "packages/beadhive-hq-storage-dolt/tests", "-m", "fence_canary"],
            ),
        ]
    raise LaneError(f"unknown suite {suite!r}")


def run_pytest(
    name: str, argv: Sequence[str], workers: int, log_dir: Path, env: Mapping[str, str]
) -> int:
    junit = log_dir / f"{name}.xml"
    command = [
        sys.executable,
        "-m",
        "pytest",
        *argv,
        "-n",
        str(workers),
        "--dist",
        "worksteal",
        "-p",
        "no:cacheprovider",
        "-rfEs",
        f"--junitxml={junit}",
    ]
    print(f"test-bd-next: [{name}] {' '.join(command[1:])}", flush=True)
    return subprocess.run(command, cwd=ROOT, env=dict(env), check=False).returncode


def rust_groups(environ: Mapping[str, str]) -> list[tuple[str, list[str]]]:
    """``(name, argv)`` for each Rust test binary the host half built (none without ``--rust``):
    the ``#[ignore]``d real-service tests, one at a time."""
    binaries = [path for path in environ.get(RUST_TESTS_ENV, "").split(os.pathsep) if path]
    return [
        (f"real-service-rust-{Path(path).name}", [path, "--ignored", "--test-threads", "1"])
        for path in binaries
    ]


def run_inside(args: argparse.Namespace) -> int:
    problems = isolation_problems(os.environ)
    if problems:
        raise LaneError("refusing to run outside a store-proof fence: " + "; ".join(problems))
    ports = ", ".join(str(p) for p in live_ports(os.environ))
    print(
        f"test-bd-next: fence OK: BH_HERMETIC_FENCE=1; 127.0.0.1:{ports} refuses; "
        f"{', '.join(LIVE_DATA_DIRS)} not writable",
        flush=True,
    )
    raw = os.environ.get("BH_TEST_BD", "")
    binary = Path(raw)
    if not (raw and binary.is_absolute() and binary.is_file()):
        raise LaneError(f"BH_TEST_BD={raw!r}: the host half names the binary; run without --inside")
    version = args.expect_version
    scratch = Path(tempfile.mkdtemp(prefix="bd-next-"))
    shim = scratch / "bin"
    shim.mkdir()
    (shim / "bd").symlink_to(binary)
    os.environ["PATH"] = f"{shim}{os.pathsep}{os.environ['PATH']}"
    for name in SHARED_SERVER_ENV:
        os.environ.pop(name, None)
    on_path = shutil.which("bd")
    version_line = bd_version("bd")
    print(
        f"test-bd-next: inside: bd on PATH {on_path} -> {Path(on_path or '').resolve()}", flush=True
    )
    print(f"test-bd-next: inside: bd --version: {version_line}", flush=True)
    if not version_matches(version_line, version):
        raise LaneError(f"bd on PATH inside the fence is not {version}: {version_line!r}")
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    rc = 0
    with contextlib.ExitStack() as stack:
        if args.inside == "real-service":
            env.update(stack.enter_context(fresh_service_store(scratch / "service")))
            env.update(dict.fromkeys(SCRATCH_OPT_INS, "1"))
        if args.inside == "fence-canary":
            base = os.environ.get(
                "BH_FENCE_CANARY_BD_RANGE", ">=1.3.0,<1.4 || ===1.4.0 || ===1.4.2"
            )
            # The default range already names the pinned 1.4.2 (bh-jwmdl7); add the version only
            # when a different test binary is under test.
            env["BH_FENCE_CANARY_BD_RANGE"] = (
                base if f"==={version}" in base else f"{base} || ==={version}"
            )
            print(
                f"test-bd-next: BH_FENCE_CANARY_BD_RANGE={env['BH_FENCE_CANARY_BD_RANGE']} "
                "(this run only)",
                flush=True,
            )
        groups = [] if args.rust_only else pytest_groups(args.inside, args.integration_scope)
        for name, argv in groups:
            group_rc = run_pytest(name, argv, args.workers, log_dir, env)
            print(f"test-bd-next: [{name}] rc={group_rc}", flush=True)
            # pytest 5 = nothing collected: a group with no test for this suite is not a failure.
            if group_rc not in (0, 5):
                rc = 1
        if args.inside == "real-service":
            rust_env = {**env, "BH_TEST_BD_EXPECT_VERSION": version}
            for name, argv in rust_groups(os.environ):
                print(f"test-bd-next: [{name}] {' '.join(argv)}", flush=True)
                group_rc = subprocess.run(argv, cwd=ROOT, env=rust_env, check=False).returncode
                print(f"test-bd-next: [{name}] rc={group_rc}", flush=True)
                if group_rc != 0:
                    rc = 1
    shutil.rmtree(scratch, ignore_errors=True)
    return rc


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="test_bd_next", description=__doc__.splitlines()[0])
    parser.add_argument("--suite", action="append", choices=SUITES)
    parser.add_argument("--integration-scope", choices=("core", "all"), default="core")
    parser.add_argument("--workers", type=int, default=WORKERS_CAP)
    parser.add_argument("--install", action="store_true", help="install the test bd if missing")
    parser.add_argument("--log-dir")
    parser.add_argument(
        "--against",
        choices=("test", "production"),
        default="test",
        help="production = the control run on the pinned bd on PATH",
    )
    parser.add_argument(
        "--rust",
        action="store_true",
        help="also run the Rust session's real-service tests (real-service suite only)",
    )
    parser.add_argument(
        "--rust-only",
        action="store_true",
        help="run only the Rust real-service tests (implies --rust and --suite real-service)",
    )
    parser.add_argument("--inside", choices=SUITES, help=argparse.SUPPRESS)
    parser.add_argument("--expect-version", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= WORKERS_CAP:
        parser.error(f"--workers must be 1..{WORKERS_CAP}")
    if args.rust_only:
        args.rust = True
        if args.suite and args.suite != ["real-service"]:
            parser.error("--rust-only runs the real-service suite alone")
        args.suite = args.suite or (None if args.inside else ["real-service"])
    if args.rust and not args.inside and "real-service" not in (args.suite or SUITES):
        parser.error("--rust needs the real-service suite")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse(argv)
    try:
        return run_inside(args) if args.inside else run_host(args)
    except (LaneError, subprocess.CalledProcessError) as exc:
        print(f"test-bd-next: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
