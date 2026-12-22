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
asks: a parity binary named here that the build does not produce, a build that fails, or a
build that produces no test binary fails; a base that cannot be diffed runs every parity
binary. A new payload-spawning test not named here simply always runs.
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

#: Native code shared by every native operation: a change here can move any parity answer.
_SHARED_NATIVE = (
    "crates/beadhive/src/catalog.rs",
    "crates/beadhive/src/native/mod.rs",
    "crates/beadhive/src/native/argv.rs",
    "crates/beadhive/src/native/env.rs",
    "crates/beadhive/src/native/capture.rs",
    "crates/beadhive/src/native/overlay.rs",
    "crates/beadhive/src/native/counter.rs",
    "crates/beadhive/src/native/ops/mod.rs",
)
#: The payload-side helper the config and bd parity binaries run in their worlds.
_PARITY_FIXTURE = "crates/beadhive/tests/fixtures/config_parity.py"
#: The payload's config code, the other side of the config parity binaries.
_PAYLOAD_CONFIG = ("src/beadhive/config*", "src/beadhive/modules/config/*")


@dataclass(frozen=True)
class ParityBinary:
    """One payload parity test binary: what it checks, and the paths that can change it."""

    checks: str
    inputs: tuple[str, ...]


PARITY: Mapping[str, ParityBinary] = {
    "native_replay": ParityBinary(
        "every native-owned operation's recorded corpus, replayed through the built shim",
        (
            "crates/beadhive/src/native/*",
            "crates/beadhive/src/catalog.rs",
            "crates/beadhive/tests/native_replay.rs",
            "tests/oracle/*",
            "tests/harness/oracle_*",
            "scripts/hermetic.sh",
        ),
    ),
    "native_config_write": ParityBinary(
        "bh config set/unset on the shim against the payload",
        (
            *_SHARED_NATIVE,
            "crates/beadhive/src/native/config/*",
            "crates/beadhive/src/native/ops/config_set.rs",
            "crates/beadhive/src/native/ops/config_unset.rs",
            "crates/beadhive/src/native/ops/config_write.rs",
            "crates/beadhive/tests/native_config_write.rs",
            _PARITY_FIXTURE,
            *_PAYLOAD_CONFIG,
        ),
    ),
    "native_config_parity": ParityBinary(
        "bh config get on the shim against the payload",
        (
            *_SHARED_NATIVE,
            "crates/beadhive/src/native/config/*",
            "crates/beadhive/src/native/ops/config_get.rs",
            "crates/beadhive/tests/native_config_parity.rs",
            _PARITY_FIXTURE,
            *_PAYLOAD_CONFIG,
        ),
    ),
    "native_bd": ParityBinary(
        "the bh bd passthrough's process edges and switch variables against the payload",
        (
            *_SHARED_NATIVE,
            "crates/beadhive/src/native/ops/bd.rs",
            "crates/beadhive/src/native/ops/bd/*",
            "crates/beadhive/tests/native_bd.rs",
            "crates/beadhive/tests/support/*",
            _PARITY_FIXTURE,
            "src/beadhive/bd_passthrough*",
        ),
    ),
}

#: Left to the full key (`just rust-test`), always.
DEFERRED = (
    "the uv-download feature build of beadhive (its clippy pass and its tests)",
    "the doctests",
)
_KIND_ORDER = {"lib": 0, "bin": 1, "test": 2}


@dataclass(frozen=True)
class Selection:
    """Which parity binaries run, each with the changed paths (and patterns) that chose it."""

    chosen: Mapping[str, tuple[tuple[str, str], ...]]
    #: Why every parity binary runs whatever changed (an undiffable base), or "".
    doubt: str = ""

    def runs(self, name: str) -> bool:
        return bool(self.doubt) or name in self.chosen


def select(
    changed: Iterable[str] | None, parity: Mapping[str, ParityBinary] = PARITY, *, doubt: str = ""
) -> Selection:
    """The parity binaries whose inputs a changed path matches; ``changed`` ``None`` is doubt."""
    if changed is None:
        return Selection({}, doubt or "the change could not be listed")
    paths = tuple(changed)
    chosen: dict[str, tuple[tuple[str, str], ...]] = {}
    for name, binary in parity.items():
        # Each touching path once, with the first of the binary's patterns it matches.
        hits = tuple(
            (path, pattern)
            for path in paths
            if (pattern := next((p for p in binary.inputs if matches_path(path, p)), None))
        )
        if hits:
            chosen[name] = hits
    return Selection(chosen)


def report(selection: Selection, parity: Mapping[str, ParityBinary] = PARITY) -> list[str]:
    """The selection and why, for the check log."""
    out = [
        "rust check subset (bh-xx29pj): fmt, clippy, every unit and non-parity test, and the "
        "parity binaries this change touches; the full key (just attest-rust) runs at submit"
    ]
    for name, binary in parity.items():
        if selection.doubt:
            out.append(f"  + {name}: runs ({selection.doubt}) -- {binary.checks}")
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
