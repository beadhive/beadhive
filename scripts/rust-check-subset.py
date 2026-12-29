#!/usr/bin/env python3
"""The rust key's check-phase test step (bh-xx29pj): `cargo test --workspace`, minus the payload
parity binaries the change does not touch.

`just check-subset-rust <base>` runs this where `bh work check` would have run `just rust-test`,
and only when the rust key's full command (`just attest-rust`) runs at submit on a remote
routing entry (`work.gate.check_subset`, `selective_validation`). The parity binaries spawn the
Python payload and dominate the key's wall time (about 130 of its 160 test seconds on the
factory); each is run here only when a path changed since `base` matches its inputs, by native
operation or by recording. Everything else the full test step runs still runs:

* the workspace is built exactly as `cargo test --workspace` builds it
  (`--no-run --message-format=json-render-diagnostics`), so no feature set changes and nothing
  is rebuilt, and each test binary cargo would run is run from that build, in its package
  directory, in cargo's order (package, then unit tests before integration tests, by name);
* every unit-test binary and every integration-test binary that is not a parity binary.

Left to the full key at submit, and printed as such: the parity binaries no changed path
touches, the `uv-download` feature build of `beadhive` (its clippy pass, which the recipe skips,
and its tests), and the doctests (none of which run today).

The selection reuses the paths impact backend's matcher (`beadhive.adapters.impact_paths`, the
same fnmatch rule as every key selector). Fail closed, as rule 4 of the Rust ADR's Decision 9
asks:

* a changed path under a watched tree (`WATCHED`: every crate, the workspace manifests and
  toolchain, the oracle tree, the test harness, the fence and the payload environment)
  that no parity binary's inputs attribute and that is not on the justified inert list
  (`INERT`) runs every parity binary, and the report says it is an unattributed
  shim/build/harness change: shim code outside the native operations (wire, process, payload,
  runtime, home, guard, bd_api_v0, main.rs, lib.rs), build.rs and buildscript, vendor, the
  manifests and lockfiles, the ownership table, a harness module the replay does not import,
  a new file anywhere in the crate;
* the per-operation attribution is explicit, file by file, so a new native file is
  unattributed until the table names it;
* a parity binary named here that the build does not produce, a build that fails, or a build
  that produces no test binary fails; a base that cannot be diffed runs every parity binary.

A new payload-spawning test not named here simply always runs.

The same inputs decide whether the ``rust`` key runs at all: :data:`KEY_SELECTORS` is derived from
them (bh-ob7h48), and the key's published selectors must equal it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from beadhive.adapters.impact_paths import matches_path

_SRC = "crates/beadhive/src/"
_OPS = f"{_SRC}native/ops/"
_TESTS = "crates/beadhive/tests/"
#: Native code shared by every native operation: a change here can move any parity answer.
#: ``native/config`` is shared: ``capture.rs``, the config operations and the bd passthrough
#: all read it.
_SHARED_NATIVE = (
    f"{_SRC}catalog.rs",
    f"{_SRC}native/mod.rs",
    f"{_SRC}native/argv.rs",
    f"{_SRC}native/env.rs",
    f"{_SRC}native/capture.rs",
    f"{_SRC}native/overlay.rs",
    f"{_SRC}native/counter.rs",
    f"{_SRC}native/config/*",
    f"{_OPS}mod.rs",
)
#: Operations only the replay exercises: each is one native-owned operation's handler, and no
#: config or bd code uses it (the use-closure guard in tests/test_rust_check_subset.py checks).
_REPLAY_ONLY_OPS = tuple(
    f"{_OPS}{op}.rs"
    for op in (
        "hive_context",
        "work_brief",
        "work_issue",
        "work_list",
        "work_ready",
        "work_show",
        "worktree_path",
    )
)
_CONFIG_WRITE_OPS = tuple(f"{_OPS}{op}.rs" for op in ("config_set", "config_unset", "config_write"))
_CONFIG_GET_OPS = (f"{_OPS}config_get.rs",)
#: The bd passthrough and the native read path it routes through (``ops/bd.rs`` and
#: ``ops/bd/route.rs`` use ``beads_api`` and ``work_read``).
_BD_OPS = (f"{_OPS}bd.rs", f"{_OPS}bd/*", f"{_OPS}beads_api.rs", f"{_OPS}work_read.rs")
#: The replay's Python side: ``native_replay.rs`` runs ``tests/harness/oracle_runner.py`` with
#: ``PYTHONPATH=tests``, which imports the ``harness`` package (its ``__init__``), the
#: ``oracle_*`` modules and ``isolation_port`` (which loads ``scripts/isolation.py``). The
#: ``oracle_*`` modules import ``beads``, which loads the bd and dolt helpers; the fence reads
#: its profiles. The guard test checks the runner's import closure stays inside this list.
_REPLAY_HARNESS = (
    "tests/harness/__init__.py",
    "tests/harness/isolation_port.py",
    "tests/harness/oracle_*",
    "tests/harness/beads.py",
    "tests/harness/bd_binary.py",
    "tests/harness/dolt_root.py",
    "scripts/isolation.py",
    "scripts/isolation-profiles.toml",
    "scripts/isolate",
    "scripts/hermetic.sh",
)
#: The payload-side helper the config and bd parity binaries run in their worlds.
_PARITY_FIXTURE = f"{_TESTS}fixtures/config_parity.py"
#: The payload's config code, the other side of the config and bd parity binaries.
_PAYLOAD_CONFIG = ("src/beadhive/config*", "src/beadhive/modules/config/*")
#: How every payload command starts and is dispatched: all four binaries go through it.
_PAYLOAD_ENTRY = (
    "src/beadhive/cli_entrypoint.py",
    "src/beadhive/cli_fastpath.py",
    "src/beadhive/cli_root.py",
    "src/beadhive/adapters/cli/*",
)
#: The payload's bd passthrough: the command, its engine, and how it routes and forwards.
_PAYLOAD_BD = (
    "src/beadhive/bd_passthrough*",
    "src/beadhive/bd.py",
    "src/beadhive/route.py",
    "src/beadhive/hive_forward.py",
)
# These are not the payload's whole import or call closure, which is about half of
# ``src/beadhive``; docs/ATTEST-KEYS.md says what is left to the full key on GitHub.


@dataclass(frozen=True)
class ParityBinary:
    """One payload parity test binary: what it checks, and the paths that can change it."""

    checks: str
    inputs: tuple[str, ...]


PARITY: Mapping[str, ParityBinary] = {
    "native_replay": ParityBinary(
        "every native-owned operation's recorded corpus, replayed through the built shim",
        (
            *_SHARED_NATIVE,
            *_REPLAY_ONLY_OPS,
            *_CONFIG_WRITE_OPS,
            *_CONFIG_GET_OPS,
            *_BD_OPS,
            f"{_TESTS}native_replay.rs",
            "tests/oracle/corpus/*",
            "tests/oracle/corpus-*/*",
            "tests/oracle/templates/*",
            *_REPLAY_HARNESS,
            *_PAYLOAD_ENTRY,
            *_PAYLOAD_BD,
            *_PAYLOAD_CONFIG,
        ),
    ),
    "native_config_write": ParityBinary(
        "bh config set/unset on the shim against the payload",
        (
            *_SHARED_NATIVE,
            *_CONFIG_WRITE_OPS,
            f"{_TESTS}native_config_write.rs",
            _PARITY_FIXTURE,
            *_PAYLOAD_ENTRY,
            *_PAYLOAD_CONFIG,
        ),
    ),
    "native_config_parity": ParityBinary(
        "bh config get on the shim against the payload",
        (
            *_SHARED_NATIVE,
            *_CONFIG_GET_OPS,
            f"{_TESTS}native_config_parity.rs",
            _PARITY_FIXTURE,
            *_PAYLOAD_ENTRY,
            *_PAYLOAD_CONFIG,
        ),
    ),
    "native_bd": ParityBinary(
        "the bh bd passthrough's process edges and switch variables against the payload",
        (
            *_SHARED_NATIVE,
            *_BD_OPS,
            f"{_TESTS}native_bd.rs",
            f"{_TESTS}support/*",
            _PARITY_FIXTURE,
            *_PAYLOAD_ENTRY,
            *_PAYLOAD_BD,
            *_PAYLOAD_CONFIG,
        ),
    ),
}

#: Where a change can move a parity answer: a changed path matching one of these that neither
#: a parity binary's inputs nor ``INERT`` attribute runs every parity binary. build.rs reads
#: the crate's ``vendor/`` copies (watched here as crate files); its repo fallbacks
#: (``docs/schemas/wire``, ``src/beadhive/assets/AGF-hint.md``) are read only when a vendored
#: copy is missing, and ``scripts/sync-crate-vendor.py --check`` holds the two equal.
WATCHED = (
    "crates/*",  # shim source, build.rs, buildscript, vendor, manifests, tests, fixtures
    "Cargo.toml",
    "Cargo.lock",
    "rust-toolchain.toml",
    ".cargo/*",
    "tests/oracle/*",  # the corpus and templates, native-owned.json and native-audit.ndjson
    "tests/harness/*",
    "scripts/hermetic.sh",
    "scripts/isolation.py",
    "pyproject.toml",  # the payload environment every parity binary spawns (uv run --locked)
    "uv.lock",
)
#: Watched paths no parity binary can see, each with why. Every other watched path is either
#: attributed by a parity binary's inputs or runs them all.
INERT: Mapping[str, str] = {
    "crates/bd-api-v0-client-gen/*": "the generator crate: beadhive does not depend on it "
    "(its output, src/bd_api_v0/generated.rs, is shim source and watched)",
    f"{_SRC}testing.rs": "#[cfg(test)]: compiled into the unit-test binary only",
    f"{_SRC}runtime/tests.rs": "#[cfg(test)]: compiled into the unit-test binary only",
    f"{_SRC}runtime/launch_tests.rs": "#[cfg(test)]: compiled into the unit-test binary only",
    f"{_SRC}wire/tests.rs": "#[cfg(test)]: compiled into the unit-test binary only",
    f"{_TESTS}bd_api_v0_support/*": "shared only by the bd_api_v0_* test binaries",
    **{
        f"{_TESTS}fixtures/{name}": "a fixture no parity binary reads"
        for name in (
            "config_edit_oracle.py",
            "probe.py",
            "pty_driver.py",
            "schema_compile.py",
            "typer-tree.json",
            "wire_conformance.py",
            "plugin/*",
        )
    },
    "tests/oracle/README.md": "documentation",
    "tests/oracle/case-baseline.json": "read by the anticheat gate, which is not a parity binary "
    "and always runs",
    "tests/harness/test_durations.json": "pytest scheduling data",
    "tests/harness/collection_index.json": "pytest collection data",
}
#: What the ``rust`` key owns besides the parity inputs: the workspace and its tools.
_KEY_WORKSPACE = (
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
#: The oracle tree whole (the ownership table and the anticheat baseline with the recordings),
#: and the environment every parity binary spawns the payload in.
_KEY_PAYLOAD = ("tests/oracle/*", "pyproject.toml", "uv.lock", ".python-version")


def _key_selectors() -> tuple[str, ...]:
    patterns = dict.fromkeys(
        (
            *_KEY_WORKSPACE,
            *(pattern for binary in PARITY.values() for pattern in binary.inputs),
            *_KEY_PAYLOAD,
        )
    )
    return tuple(
        pattern
        for pattern in patterns
        if not any(other != pattern and matches_path(pattern, other) for other in patterns)
    )


#: The ``rust`` key's selectors (``work.attest.keys``, the operator's to publish): every parity
#: input. Payload code outside it can still move a parity answer (`config set` and `config unset`
#: in cli.py, bh-g7m2no); docs/ATTEST-KEYS.md says what is left out.
KEY_SELECTORS = _key_selectors()

#: Left to the full key (`just rust-test`), always.
DEFERRED = (
    "the uv-download feature build of beadhive (its clippy pass and its tests)",
    "the doctests",
)
_KIND_ORDER = {"lib": 0, "bin": 1, "test": 2}


#: What the report says of a path that runs every parity binary.
UNATTRIBUTED = "unattributed shim/build/harness change"


@dataclass(frozen=True)
class Selection:
    """Which parity binaries run, each with the changed paths (and patterns) that chose it."""

    chosen: Mapping[str, tuple[tuple[str, str], ...]]
    #: Why every parity binary runs whatever changed (an undiffable base), or "".
    doubt: str = ""
    #: Changed watched paths nothing attributes: each runs every parity binary.
    unattributed: tuple[str, ...] = ()

    def runs(self, name: str) -> bool:
        return bool(self.doubt or self.unattributed) or name in self.chosen


def inert(path: str, parity: Mapping[str, ParityBinary] = PARITY) -> str | None:
    """Why no parity binary can see ``path``, or ``None``: an ``INERT`` entry, or a crate
    integration-test file (``tests/<name>.rs``) that is not a parity binary's (each such file
    is its own test binary, so it cannot change another)."""
    reason = next((why for pattern, why in INERT.items() if matches_path(path, pattern)), None)
    if reason is not None:
        return reason
    if path.startswith(_TESTS) and path.endswith(".rs"):
        stem = path[len(_TESTS) : -len(".rs")]
        if "/" not in stem and stem not in parity:
            return "a test binary that is not a parity binary"
    return None


def watched(path: str) -> bool:
    """Whether a change to ``path`` can move a parity answer unless something attributes it."""
    return any(matches_path(path, pattern) for pattern in WATCHED)


def select(
    changed: Iterable[str] | None, parity: Mapping[str, ParityBinary] = PARITY, *, doubt: str = ""
) -> Selection:
    """The parity binaries whose inputs a changed path matches; ``changed`` ``None`` is doubt.

    A watched path no binary's inputs match and that is not :func:`inert` is unattributed, and
    runs every parity binary."""
    if changed is None:
        return Selection({}, doubt or "the change could not be listed")
    paths = tuple(changed)
    chosen: dict[str, tuple[tuple[str, str], ...]] = {}
    attributed: set[str] = set()
    for name, binary in parity.items():
        # Each touching path once, with the first of the binary's patterns it matches.
        hits = tuple(
            (path, pattern)
            for path in paths
            if (pattern := next((p for p in binary.inputs if matches_path(path, p)), None))
        )
        if hits:
            chosen[name] = hits
            attributed.update(path for path, _pattern in hits)
    unattributed = tuple(
        path
        for path in paths
        if path not in attributed and watched(path) and inert(path, parity) is None
    )
    return Selection(chosen, unattributed=unattributed)


def report(selection: Selection, parity: Mapping[str, ParityBinary] = PARITY) -> list[str]:
    """The selection and why, for the check log."""
    out = [
        "rust check subset (bh-xx29pj): fmt, clippy, every unit and non-parity test, and the "
        "parity binaries this change touches; the full key (just attest-rust) runs at submit"
    ]
    unattributed = selection.unattributed
    for name, binary in parity.items():
        if selection.doubt:
            out.append(f"  + {name}: runs ({selection.doubt}) -- {binary.checks}")
        elif unattributed:
            shown = ", ".join(unattributed[:3])
            more = f" and {len(unattributed) - 3} more" if len(unattributed) > 3 else ""
            out.append(f"  + {name}: runs ({UNATTRIBUTED}: {shown}{more}) -- {binary.checks}")
        elif name in selection.chosen:
            hits = selection.chosen[name]
            shown = ", ".join(f"{path} ({pattern})" for path, pattern in hits[:3])
            more = f" and {len(hits) - 3} more" if len(hits) > 3 else ""
            out.append(f"  + {name}: runs, touched by {shown}{more} -- {binary.checks}")
        else:
            out.append(
                f"  - {name}: not run here, no changed path matches its inputs; the full key "
                f"runs it at submit -- {binary.checks}"
            )
    out.extend(f"  - {item}: not run here; the full key runs them at submit" for item in DEFERRED)
    return out


@dataclass(frozen=True)
class TestBinary:
    """One test executable cargo built: ``kind`` is ``lib``, ``bin`` or ``test``."""

    package: str
    kind: str
    name: str
    executable: str
    package_dir: str
    sort: tuple = field(compare=False, default=())


def parse_artifacts(lines: Iterable[str]) -> list[TestBinary]:
    """The test executables in `cargo --message-format=json` output, in cargo's run order."""
    found: dict[str, TestBinary] = {}
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get("reason") != "compiler-artifact" or not message.get("executable"):
            continue
        if not (message.get("profile") or {}).get("test"):
            continue
        target = message.get("target") or {}
        kinds = [kind for kind in target.get("kind") or () if kind in _KIND_ORDER]
        if not kinds:
            continue
        package = str(message.get("package_id", ""))
        manifest = str(message.get("manifest_path", ""))
        name = str(target.get("name", ""))
        kind = kinds[0]
        package_name = Path(manifest).parent.name if manifest else package
        found[message["executable"]] = TestBinary(
            package=package_name,
            kind=kind,
            name=name,
            executable=str(message["executable"]),
            package_dir=str(Path(manifest).parent) if manifest else ".",
            sort=(package_name, _KIND_ORDER[kind], name),
        )
    return sorted(found.values(), key=lambda binary: binary.sort)


def plan(
    binaries: Sequence[TestBinary],
    selection: Selection,
    parity: Mapping[str, ParityBinary] = PARITY,
) -> tuple[list[TestBinary], list[str]]:
    """The binaries to run, and every problem (a parity binary the build did not produce)."""
    integration = {binary.name for binary in binaries if binary.kind == "test"}
    problems = [
        f"parity binary {name!r} is not among the built test binaries: update "
        f"scripts/rust-check-subset.py (a check that cannot run fails)"
        for name in parity
        if name not in integration
    ]
    if not binaries:
        problems.append("the build produced no test binary")
    run = [
        binary
        for binary in binaries
        if not (binary.kind == "test" and binary.name in parity and not selection.runs(binary.name))
    ]
    return run, problems


def changed_paths(base: str, git: Callable[[Sequence[str]], subprocess.CompletedProcess]):
    """Every path the change since ``base`` touches (both sides of a rename), or ``None``."""
    done = git(["git", "diff", "--name-only", "--no-renames", base, "HEAD", "--"])
    if done.returncode != 0:
        return None
    return [line for line in done.stdout.splitlines() if line.strip()]


def _git(argv: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), capture_output=True, text=True, check=False)  # noqa: S603


def _build(argv: Sequence[str]) -> tuple[int, list[str]]:
    done = subprocess.run(  # noqa: S603
        list(argv), stdout=subprocess.PIPE, text=True, check=False
    )
    return done.returncode, done.stdout.splitlines()


def _run_binary(binary: TestBinary) -> int:
    env = dict(os.environ, CARGO_MANIFEST_DIR=binary.package_dir)
    return subprocess.run(  # noqa: S603
        [binary.executable], cwd=binary.package_dir, env=env, check=False
    ).returncode


BUILD = ("cargo", "test", "--workspace", "--no-run", "--message-format=json-render-diagnostics")


def main(
    argv: Sequence[str] | None = None,
    *,
    git: Callable[[Sequence[str]], subprocess.CompletedProcess] = _git,
    build: Callable[[Sequence[str]], tuple[int, list[str]]] = _build,
    run_binary: Callable[[TestBinary], int] = _run_binary,
    clock: Callable[[], float] = time.monotonic,
    echo: Callable[[str], None] | None = None,
) -> int:
    echo = echo or (lambda line: print(line, flush=True))  # in order with cargo's own output
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or not args[0].strip():
        echo("usage: rust-check-subset.py <base-rev>")
        return 2
    base = args[0].strip()
    changed = changed_paths(base, git)
    selection = select(changed, doubt=f"the change since {base[:12]} could not be listed")
    for line in report(selection):
        echo(line)
    rc, lines = build(BUILD)
    if rc != 0:
        echo(f"rust check subset: `{' '.join(BUILD)}` exited {rc}")
        return rc
    run, problems = plan(parse_artifacts(lines), selection)
    if problems:
        for problem in problems:
            echo(f"rust check subset: {problem}")
        return 1
    for binary in run:
        echo(f"     Running {binary.kind} {binary.package}::{binary.name} ({binary.executable})")
        started = clock()
        code = run_binary(binary)
        elapsed = clock() - started
        if code != 0:
            echo(f"rust check subset: {binary.package}::{binary.name} failed (exit {code})")
            return code if code > 0 else 101
        echo(f"  ✓ {binary.package}::{binary.name} ({elapsed:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
