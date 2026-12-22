#!/usr/bin/env python3
"""Runner-side helper for ``.github/workflows/validate.yml`` (bh-d0q7vs).  Standard library only.

The advisory GitHub Actions lane runs ``just attest-<key>`` (one shard of it, when the request
shards the key) on a hosted runner.  This script holds the parts that are too long or too
fragile for workflow YAML; the wire contract (request, verdict and collect documents, artifact
names) lives in ``beadhive.bootstrap.remote_validation`` and is never redefined here.

``run --key K --index I --count N --out DIR [--github-output FILE]``
    Runs the key under the LOCAL key environment (``GITHUB_ACTIONS`` and ``CI`` removed,
    ``NO_COLOR=1``, ``OTEL_SDK_DISABLED=true``, a short ``TMPDIR`` under ``/tmp``) and writes
    ``DIR/key.log`` plus ``DIR/junit-keys.txt.gz`` (the ``classname::name`` of every JUnit test
    case, one per line, for the disjointness proof).  ``count == 1`` runs exactly
    ``just attest-<key>``.  ``count > 1`` expands the recipe (``just --dry-run``, recursing into
    ``just <recipe>`` lines), runs the lines in order and appends the shard selection to the ONE
    ``scripts/pytest_with_report.py`` line (fail closed when there is not exactly one).  The
    selection is :mod:`validate_shard_plugin` (``-p``, on the lane's own command line, never in
    ``PYTEST_ADDOPTS``: the suite starts nested pytest runs that inherit the environment).
    Prints and appends ``rc=``, ``wall_seconds=`` and ``junit_expected=`` to ``--github-output``.
    Exits 0 whatever the key's result so the verdict is always written; exit 2 = usage error.

    **The validator writes the fence proof, never the candidate (bh-08gx1e, trust ADR 7).**  The
    proof goes to ``--proof FILE`` (default ``DIR/fence-proof.json``; removed first), a path the
    candidate cannot write.  For every key NOT in ``--not-applicable-keys``, every command the
    key runs from the candidate's tree -- its recipe expansion (``just --dry-run``, whose
    backticks are candidate code) included -- runs inside THIS script's own fence (``fence``
    below), and that fence writes the four checks it asserted to ``FILE`` before the command
    starts.  The candidate's own ``scripts/isolate`` still fences its legs inside it, but its
    proof is never asked for: ``BH_FENCE_PROOF`` is removed from the key's environment, and the
    candidate's ``scripts/isolation.py`` never runs as the validator.  A key in
    ``--not-applicable-keys`` (the validator's list, never the candidate's recipe) runs
    unfenced, gets a ``not-applicable`` proof written by this script, and neither
    ``BH_FENCE_PROOF`` nor ``FILE`` is in its environment.

``fence --checkout DIR [--proof FILE] [--tmpdir T] [--share-network] -- CMD...``
    Runs CMD in a bubblewrap fence around the checkout DIR, built by the isolation port
    (``isolation.py``) and the ``gate`` profile (``isolation-profiles.toml``) that sit beside THIS
    script -- the validator's copies, in the validator path set -- never the checkout's.  bwrap
    is required (an explicit ``bwrap`` selection: no unfenced fallback, exit 125 without it).
    No cache-locality helper (it would run the checkout's Python outside the fence), the
    container-runtime sockets hidden, a tmpfs over ``/run`` (a read-only ``/`` still lets the
    command ``connect()`` to the host user's session bus, and ``systemd-run --user`` would run
    a command outside the fence as the host user: every host socket under ``/run`` is hidden;
    only the resolver file ``/etc/resolv.conf`` points into is re-bound, read-only), and a new
    session (no terminal input injection).  With ``--proof`` the four checks run inside the same
    fence first and FILE records them; FILE must not be writable inside the fence.
    ``--share-network`` keeps the host network: the containment the setup action runs the
    candidate's ``uv sync`` in, so its build hooks never run on the bare runner.  Exit status is
    CMD's.

``collect --key K --count N --out DIR [--tree T --sha C] [--github-output FILE]``
    The same expanded lines with ``--collect-only -q`` appended to the pytest line: the key's
    full selection.  Writes ``DIR/collect-ids.txt.gz``, ``DIR/selection.json`` (the counts, the
    collection's exit status and ``ok``, and the tree and commit given as ``--tree`` /
    ``--sha``: what the job measured before any candidate code ran) and the outputs
    ``collect_rc=``, ``collect_ok=``, ``selected=``, ``deselected=`` and ``ids=``.  The two files
    are the ``selection-<key>-of-<N>`` artifact ``validate-dispatch.yml``'s collect job uploads
    while the shards run (bh-kw7p2o).

``disjoint --key K --count N --shards-dir DIR --ids FILE [--github-output FILE]``
    Compares the multiset of test ids the shards' JUnit reports ran (``DIR/junit-<key>-<i>-of-<N>/
    junit-keys.txt.gz``) with the full selection (``--ids``).  Any overlap, loss or surprise
    makes ``disjoint=false``.  This is the proof the contract leaves to the workflow: the
    contract reconciles counts only.

``partition --key K --count N --shards-dir DIR --selection SEL --tree T --sha C
[--github-output FILE]``
    ``validate-dispatch.yml``'s partition check (bh-kw7p2o), run by a job that never checks out
    or runs the candidate: data only, nothing it reads is executed.  ``SEL`` is the downloaded
    ``selection-<key>-of-<N>`` artifact (``collect`` above), ``DIR`` holds the shards'
    ``junit-<key>-<i>-of-<N>`` artifacts; both are untrusted.  Fail-closed: a missing or
    malformed selection, one that names another key, shard count, tree or commit, a collection
    that failed or whose count is not its id list's length, a shard's missing or unreadable test
    list, and every test id the shards ran more or fewer times than it was selected (a missing,
    duplicate or extra id) each make ``partitioned=false``.  Prints the report as JSON and
    appends ``partitioned=``, ``selected=`` and ``deselected=`` (0 unless partitioned) to
    ``--github-output``; exits 0 either way, so the collect document is always written.

``leg --key K --leg I --legs N --out DIR [--tree T --sha C] [--cache-mode M]
[--cache-entry KEY=SHA] [--not-applicable-keys L] [--github-output FILE]``
    ``validate-dispatch.yml``'s ``leg`` job (bh-b0sb1d): one of N parallel legs of a key whose
    recipe is a list of leaves (the rust key: fmt, clippy, test, the bd /v0 client check,
    deny).  The leaves are the recipe's unindented ``just <recipe>`` lines (its dry run), in
    order; leaf ``j`` (0-based) belongs to leg ``j % N + 1``, so the legs partition them by
    construction.  The leg runs the key's own ``just attest-<key>`` with a ``just`` shim first
    on PATH that skips the leaves another leg runs and is the real ``just`` for everything else
    (the recipe's other lines -- its guard and preamble -- run in every leg that runs); a leg
    with no leaf runs nothing, except leg 1, which always runs the recipe.  ``--cache-entry
    KEY=MANIFEST_SHA256`` (with ``--cache-mode restore-verified`` only, and then required) records
    the verified seed restore (``validate_leg_seed.py settle``).  Only a key in
    ``--not-applicable-keys`` can be a leg (legs run unfenced), and a key that runs pytest is
    refused: it is sharded by tests, never by legs.  Writes ``DIR/leg.json`` (the leaves, this
    leg's share, what it ran, its exit code and wall time, the cache mode and the measured tree
    and commit) and ``DIR/key.log``, and appends ``rc=`` and ``wall_seconds=``.  Exits 0
    whatever the leaves' result.

``legs-combine --key K --legs N --legs-dir DIR --tree T --sha C --out DIR [--proof FILE]
[--not-applicable-keys L] [--github-output FILE]``
    The ``legs-verdict`` job's step: data only, never candidate code.  Reads the N downloaded
    ``leg-<key>-leg-<i>-of-<N>`` artifacts (untrusted) and folds them into the key's ONE
    result: a leg that exited non-zero makes the key fail with the first such exit code (leg
    order); otherwise a missing or malformed leg, a leg naming another key, leg, tree or commit,
    legs that disagree on the leaves, or a share that is not the index rule's is an error, never
    a pass.  Writes ``DIR/legs.json`` (the report), ``DIR/key.log`` (every leg's log) and the
    validator's ``not-applicable`` proof to ``--proof``, and appends ``rc=`` (empty on error),
    ``wall_seconds=`` (the slowest leg), ``cache_mode=`` and ``legs_ok=``.  The key's cache mode
    is ``restore-unverified`` or ``save`` when any leg's is (advisory), else
    ``restore-verified`` when any leg's is, with every such leg's entry, else ``none``; it is
    also written to ``DIR/cache.json`` (``{mode, entries}``) for the verdict CLI.

``cache-key --key K --leg I --legs N --checkout DIR [--github-output FILE]``
    The opt-in compile cache's exact key for one leg (bh-b0sb1d): the key, the leg, the
    runner's OS and architecture, a digest of the toolchain (``rustc -vV`` in the checkout and
    its ``rust-toolchain.toml``/``rust-toolchain`` and ``rustfmt-nightly.toml``) and a digest of
    ``Cargo.lock``.  Appends ``cache_key=`` and ``enabled=`` (false without a ``Cargo.lock``).
    GitHub's cache scope is the ref, and every dispatch runs on the default branch, so a key
    does not separate trust domains: an entry restored without verification is recorded
    ``restore-unverified`` (a miss that saves, ``save``), which the verifier never counts
    (trust ADR section 1, condition 9).  Only a seed the legs verified before restoring it
    (``validate_leg_seed.py``, Amendment LC, LC.2) is ``restore-verified`` and counts.  Also
    appends the two full digests the key abbreviates, ``toolchain_digest=`` and
    ``lock_digest=`` (64 hex each, empty when disabled): the seed manifest's fields (trust ADR
    Amendment LC, LC.1; ``scripts/validate_seed.py``).

``content-digest --path P [--path P ...] [--base DIR] [--github-output FILE]``
    The deterministic content digest of the compile cache's paths (bh-17yfzl; trust ADR
    Amendment LC, LC.1 and LC.2): what the seed workflow signs and what a leg recomputes after
    an exact-key restore, with THIS script either way, so the two cannot disagree on the rule.
    Each ``P`` is a path as the cache step names it (``candidate/target``, ``~/.cargo/...``):
    ``~`` is the home directory, a relative path is under ``--base`` (default the working
    directory).  The digest is the sha256 of a header line, then per path in the given order
    ``root`` + the path + ``absent`` or ``dir``, then every entry under it sorted by its
    relative path's bytes: a directory, a regular file (its executable bit, size, mtime in whole
    seconds and the sha256 of its bytes) or a symlink (the sha256 of its link text).  Fields are
    NUL-separated, so no file name can forge a line.  The mtime is content: cargo's freshness
    reads it, so a restored file with the seed's bytes and another mtime is another cache.  A
    root that is a symlink or not a directory, any other file type and a path holding a newline
    are refused (exit 2).  Appends ``content_digest=``, ``files=`` and ``bytes=``.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

PYTEST_LINE_MARKER = "scripts/pytest_with_report.py"
#: ``just <recipe>`` (a bare recipe call) is expanded; any other line is a command.
_JUST_CALL = re.compile(r"^just ([A-Za-z0-9_-]+)$")
#: ``<selected>/<total> tests collected (<deselected> deselected)``; both parts are optional.
_COLLECTED = re.compile(r"(\d+)(?:/(\d+))? tests? collected(?: \((\d+) deselected\))?")
_NODE_ID = re.compile(r"^[^\s:]+\.py::.+$")
_PLUGIN_NAME = "validate_shard_plugin"
JUNIT_KEYS_FILE = "junit-keys.txt.gz"
COLLECT_IDS_FILE = "collect-ids.txt.gz"
#: The collect job's counts beside its ids, in the ``selection-<key>-of-<N>`` artifact.
SELECTION_FILE = "selection.json"
SELECTION_SCHEMA = 1
_OBJECT_ID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
DEFAULT_TMPDIR = "/tmp/bh-validate-tmp"  # noqa: S108 - short on purpose (unix socket paths)
SHARD_DIR = Path("/opt/bh-validate/pyextra")
SHARD_DURATIONS = Path("/opt/bh-validate/durations.json")
DURATIONS_SOURCE = Path("tests/harness/test_durations.json")
#: The candidate's isolation port would write a proof to the file this names (bh-5s1ozj); the
#: validator never sets it for the key (bh-08gx1e) and removes it when the runner inherits it.
FENCE_PROOF_ENV = "BH_FENCE_PROOF"
FENCE_PROOF_FILE = "fence-proof.json"
#: A recipe line that runs through the isolation front door is a fenced leg (trust ADR 7).  Only
#: a test reads it now: it pins the workflows' not-applicable lists to this repo's recipes.
_FENCE_FRONT_DOORS = re.compile(r"scripts/isolate\b|isolation\.py|hermetic\.sh")
#: The validator's own fence (bh-08gx1e): the port and profiles beside THIS script.
ISOLATION_PORT = "isolation.py"
ISOLATION_PROFILES = "isolation-profiles.toml"
FENCE_PROFILE = "gate"
#: The parent of the validator fence's scratch root.  Short: the candidate's own fence nests its
#: scratch root under it, and unix socket paths are capped at 108 bytes.
FENCE_TMPDIR = "/tmp"  # noqa: S108
#: Container-runtime sockets: a fenced process that reaches one owns the host (it can start a
#: privileged container), so the validator's fence hides them behind /dev/null.  Those under
#: /run are already hidden by the fence's private /run; the masks cover a host that keeps one
#: elsewhere.
HOST_ESCAPE_SOCKETS = (
    "/run/docker.sock",
    "/var/run/docker.sock",
    "/run/containerd/containerd.sock",
    "/run/podman/podman.sock",
    "/run/buildkit/buildkitd.sock",
)
_KEY_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


#: A leg-split key's leaf: an unindented ``just <recipe>`` line of its dry run (bh-b0sb1d).
_LEAF = re.compile(r"^just ([A-Za-z0-9_-]+)$")
LEG_FILE = "leg.json"
LEG_SCHEMA = 1
LEGS_FILE = "legs.json"
KEY_LOG = "key.log"
#: The shim appends ``ran <recipe>`` / ``skipped <recipe>`` here for every call it sees.
LEAF_LOG = "leaves.log"
#: What a leg did with the compile cache (remote_attestation.CACHE_MODES).  ``restore-verified``
#: is a restore whose content matched a signed seed manifest (``validate_leg_seed.py``, trust ADR
#: Amendment LC, LC.2) and carries exactly one cache entry naming that manifest; every other mode
#: carries none.
LEG_CACHE_MODES = ("none", "restore-verified", "restore-unverified", "save")
_CACHE_ENTRY = re.compile(r"^(?P<key>bh-validate-[a-z0-9._-]+)=(?P<manifest>[0-9a-f]{64})$")
#: legs-combine's cache file: the key's one cache state, read by the verdict CLI.
LEGS_CACHE_FILE = "cache.json"
#: A leg's ``just`` shim (bh-b0sb1d).  A single-argument call of a leaf another leg runs is a
#: no-op; any other call is the real ``just``, with the shim off PATH and its variables gone, so
#: only the key recipe's own lines see it.
LEG_SHIM = """#!/bin/sh
# validate_runner.py leg: skip the leaves another leg runs; everything else is the real just.
if [ "$#" -eq 1 ]; then
  for skip in $BH_VALIDATE_LEG_SKIP; do
    if [ "$1" = "$skip" ]; then
      echo "validate leg: skipping just $1 (another leg runs it)"
      printf 'skipped %s\\n' "$1" >>"$BH_VALIDATE_LEG_LOG"
      exit 0
    fi
  done
  printf 'ran %s\\n' "$1" >>"$BH_VALIDATE_LEG_LOG"
fi
real="$BH_VALIDATE_REAL_JUST"
PATH="$BH_VALIDATE_LEG_PATH"
export PATH
unset BH_VALIDATE_LEG_SKIP BH_VALIDATE_REAL_JUST BH_VALIDATE_LEG_LOG BH_VALIDATE_LEG_PATH
exec "$real" "$@"
"""


class RunnerError(Exception):
    """The key cannot be run as requested (not a test failure)."""


def key_environment(base: Mapping[str, str], tmpdir: str = DEFAULT_TMPDIR) -> dict[str, str]:
    """The local key environment: no CI markers, no colour, no telemetry, a short TMPDIR."""
    env = {k: v for k, v in base.items() if k not in {"GITHUB_ACTIONS", "CI"}}
    env.update({"NO_COLOR": "1", "OTEL_SDK_DISABLED": "true", "TMPDIR": tmpdir})
    # just exports this from the justfile; expanded lines run outside just, so set it the same way.
    env.setdefault("PYTEST_XDIST_AUTO_NUM_WORKERS", "16")
    return env


def expand(recipe: str, dry_run: Callable[[str], str]) -> list[str]:
    """The recipe's command lines, recursing into bare ``just <recipe>`` lines."""
    lines: list[str] = []
    for raw in dry_run(recipe).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        call = _JUST_CALL.match(line)
        if call:
            lines.extend(expand(call.group(1), dry_run))
        else:
            lines.append(line)
    return lines


def write_not_applicable_proof(path: Path) -> None:
    """Record that the key has no fenced leg; only a missing proof otherwise means unfenced.

    The verdict step reads this as ``not-applicable``, and the verifier counts that state only
    for keys the operator lists in ``fence_exempt_keys``.
    """
    checks = {"flag": None, "home_hidden": None, "git_readonly": None, "network_closed": None}
    document = {"state": "not-applicable", "mechanism": None, "checks": checks}
    path.write_text(json.dumps(document, sort_keys=True) + "\n", encoding="utf-8")


def just_dry_run(recipe: str, env: Mapping[str, str] | None = None) -> str:
    """The recipe's dry run, UNFENCED: only for a key the validator does not fence."""
    done = subprocess.run(  # noqa: S603
        ["just", "--dry-run", recipe],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env=None if env is None else dict(env),
    )
    if done.returncode != 0:
        raise RunnerError(
            f"just --dry-run {recipe} failed ({done.returncode}): {done.stderr.strip()}"
        )
    return done.stderr  # just prints a dry run's lines to stderr


def parse_keys(text: str) -> frozenset[str]:
    """A comma- or space-separated key list (``--not-applicable-keys``); RunnerError on a bad
    name."""
    keys = frozenset(part for part in re.split(r"[\s,]+", text or "") if part)
    bad = sorted(key for key in keys if not _KEY_NAME.match(key))
    if bad:
        raise RunnerError(f"--not-applicable-keys names a key that is not a key name: {bad}")
    return keys


def host_escape_sockets(uid: int | None = None) -> tuple[str, ...]:
    """:data:`HOST_ESCAPE_SOCKETS` plus the rootless runtimes' sockets of *uid* (default: ours)."""
    uid = os.getuid() if uid is None else uid
    rootless = (f"/run/user/{uid}/docker.sock", f"/run/user/{uid}/podman/podman.sock")
    return (*HOST_ESCAPE_SOCKETS, *rootless)


def fence_prefix(checkout: str, proof: Path | None, tmpdir: str = FENCE_TMPDIR) -> list[str]:
    """The argv that runs a command in the validator's own fence (this script's ``fence``).

    ``-I``: the interpreter ignores ``PYTHON*`` variables, the user site and the cwd, so nothing
    the environment or the checkout holds runs as the validator.
    """
    argv = [sys.executable, "-I", str(Path(__file__).resolve()), "fence", "--checkout", checkout]
    if proof is not None:
        argv += ["--proof", str(proof)]
    return [*argv, "--tmpdir", tmpdir, "--"]


def fenced_dry_run(prefix: Sequence[str], env: Mapping[str, str]) -> Callable[[str], str]:
    """:func:`just_dry_run` inside the validator's fence: a justfile's backticks are candidate
    code, and a dry run evaluates them."""

    def dry_run(recipe: str) -> str:
        script = 'exec just --dry-run "$1" 2>&1 >/dev/null'  # the listing on stdout, alone
        done = subprocess.run(  # noqa: S603
            [*prefix, "sh", "-c", script, "sh", recipe],
            capture_output=True,
            text=True,
            check=False,
            env=dict(env),
        )
        if done.returncode != 0:
            detail = f"{done.stdout.strip()} {done.stderr.strip()}".strip()
            raise RunnerError(
                f"just --dry-run {recipe} failed in the validator's fence"
                f" ({done.returncode}): {detail}"
            )
        return done.stdout

    return dry_run


def load_isolation_port(directory: Path | None = None):
    """The isolation port beside THIS script (the validator's copy), loaded by file path.

    Never the checkout's: the module is registered under its own name, so a candidate's
    ``scripts/isolation.py`` (importable as ``isolation`` from its tree) is never consulted.
    """
    path = (directory or Path(__file__).resolve().parent) / ISOLATION_PORT
    spec = importlib.util.spec_from_file_location("bh_validator_isolation", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise RunnerError(f"the validator's isolation port {path} is missing")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def pytest_lines(lines: Sequence[str]) -> list[int]:
    return [i for i, line in enumerate(lines) if PYTEST_LINE_MARKER in line]


def shard_arguments(count: int, index: int, durations: Path) -> str:
    """The shard selection, appended to the lane's pytest line (never to ``PYTEST_ADDOPTS``)."""
    return (
        f"-p {_PLUGIN_NAME} --bh-shard-count {count} --bh-shard-index {index} "
        f"--bh-shard-durations {durations}"
    )


def command_lines(lines: Sequence[str], extra: str, *, key: str) -> list[str]:
    """``lines`` with ``extra`` appended to the one pytest line; fail closed on any other count."""
    hits = pytest_lines(lines)
    if len(hits) != 1:
        raise RunnerError(
            f"attest-{key}: expected exactly one {PYTEST_LINE_MARKER} line to select from,"
            f" found {len(hits)}"
        )
    out = list(lines)
    out[hits[0]] = f"{out[hits[0]]} {extra}"
    return out


def parse_collected(output: str) -> tuple[int, int] | None:
    """``(selected, deselected)`` from the last pytest ``N tests collected`` line, or None."""
    found = None
    for match in _COLLECTED.finditer(output):
        found = (int(match.group(1)), int(match.group(3) or 0))
    return found


def collected_ids(output: str) -> list[str]:
    """The node ids ``pytest --collect-only -q`` printed, in order."""
    return [line.rstrip() for line in output.splitlines() if _NODE_ID.match(line)]


def junit_key(nodeid: str) -> str:
    """Map a pytest nodeid onto the ``classname::name`` form JUnit reports use.

    The same mapping as ``tests/harness/duration_order.junit_key`` (kept here so the runner needs
    nothing from the candidate's test tree beyond this script).
    """
    path, _, rest = nodeid.partition("::")
    module = path.removesuffix(".py").replace("/", ".")
    # A parametrize id may itself contain "::" (``[[::1]:80]``); only the part before "[" is a path.
    head, bracket, params = rest.partition("[")
    *classes, name = head.split("::") if head else [""]
    name += bracket + params
    return f"{'.'.join([module, *classes])}::{name}"


def nodeid_of_duration_key(key: str, exists: Callable[[Path], bool] = Path.is_file) -> str | None:
    """Invert :func:`junit_key` for a durations-table entry; None when its module is gone."""
    classname, sep, name = key.partition("::")
    if not sep:
        return None
    module: list[str] = []
    for segment in classname.split("."):
        if segment[:1].isupper():
            break
        module.append(segment)
    classes = classname.split(".")[len(module) :]
    path = "/".join(module) + ".py"
    if not module or not exists(Path(path)):
        return None
    return "::".join([path, *classes, name])


def shard_durations(source: Path, target: Path) -> int:
    """Write ``{nodeid: seconds}`` from the tree's durations table; the mapped entry count."""
    out: dict[str, float] = {}
    try:
        tests = json.loads(source.read_text(encoding="utf-8")).get("tests", {})
    except (OSError, ValueError):
        tests = {}
    for key, seconds in tests.items():
        node = nodeid_of_duration_key(key)
        if node is not None:
            out[node] = float(seconds)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out, sort_keys=True), encoding="utf-8")
    return len(out)


def junit_case_keys(reports: Iterable[Path]) -> list[str]:
    """``classname::name`` of every test case in the JUnit reports, with repeats."""
    keys: list[str] = []
    for report in reports:
        for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314 - our own reports
            keys.append(f"{case.get('classname', '')}::{case.get('name', '')}")
    return keys


def write_lines_gz(path: Path, lines: Iterable[str]) -> None:
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.writelines(f"{line}\n" for line in sorted(lines))


def read_lines_gz(path: Path) -> list[str]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [line.rstrip("\n") for line in handle if line.rstrip("\n")]


def disjointness(
    full: Sequence[str], shards: Mapping[int, Sequence[str] | None], *, count: int
) -> dict:
    """Compare the shards' ran tests (JUnit keys) with the full selection's, as multisets.

    ``full`` are JUnit keys of the unsharded selection; ``shards`` maps shard index to its ran
    keys (None = that shard's key list is missing).  ``ok`` only when the shard indexes are
    exactly ``1..count``, none is missing and the union equals the selection with no repeat.
    """
    problems: list[str] = []
    expected = Counter(full)
    seen: Counter[str] = Counter()
    missing = [i for i in range(1, count + 1) if shards.get(i) is None]
    unexpected = sorted(set(shards) - set(range(1, count + 1)))
    if missing:
        problems.append(f"shard key lists missing for shards {missing}")
    if unexpected:
        problems.append(f"unexpected shard indexes {unexpected}")
    for index, keys in shards.items():
        if keys is not None and index in range(1, count + 1):
            seen.update(keys)
    overlap = sorted((seen - expected).keys())  # ran more often than selected
    lost = sorted((expected - seen).keys())  # selected, never (enough) ran
    if overlap:
        problems.append(f"{sum((seen - expected).values())} test(s) ran more often than selected")
    if lost:
        problems.append(f"{sum((expected - seen).values())} selected test(s) did not run")
    return {
        "ok": not problems,
        "problems": problems,
        "selected": sum(expected.values()),
        "ran": sum(seen.values()),
        "overlap_examples": overlap[:5],
        "lost_examples": lost[:5],
    }


def _emit(github_output: str | None, **values: object) -> None:
    text = "".join(f"{name}={value}\n" for name, value in values.items())
    sys.stdout.write(text)
    if github_output:
        with open(github_output, "a", encoding="utf-8") as handle:  # noqa: PTH123
            handle.write(text)


def _stream(command: Sequence[str] | str, env: Mapping[str, str], log) -> int:
    """Run ``command`` (argv list, or a line for ``sh -cu``), teeing its output to ``log``."""
    argv = ["sh", "-cu", command] if isinstance(command, str) else list(command)
    proc = subprocess.Popen(  # noqa: S603
        argv,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    assert proc.stdout is not None  # noqa: S101
    for chunk in proc.stdout:
        sys.stdout.write(chunk)
        log.write(chunk)
    return proc.wait()


def _prepare_environment(args: argparse.Namespace) -> tuple[dict[str, str], Path]:
    reports = os.environ.get("BH_TEST_REPORT_DIR")
    if not reports:
        raise RunnerError("BH_TEST_REPORT_DIR must be set (the key's JUnit report directory)")
    Path(reports).mkdir(parents=True, exist_ok=True)
    env = key_environment(os.environ, args.tmpdir)
    Path(args.tmpdir).mkdir(parents=True, exist_ok=True)
    return env, Path(reports)


def _install_plugin(env: dict[str, str]) -> None:
    """Make ``-p validate_shard_plugin`` importable for the lane only, never for this script."""
    SHARD_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).with_name(f"{_PLUGIN_NAME}.py"), SHARD_DIR / f"{_PLUGIN_NAME}.py")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SHARD_DIR), env.get("PYTHONPATH", "")]))


def _proof_path(args: argparse.Namespace, out: Path) -> Path:
    proof = Path(args.proof).resolve() if args.proof else out.resolve() / FENCE_PROOF_FILE
    if _within_path(proof, Path.cwd().resolve()):
        raise RunnerError(f"--proof {proof} is inside the checkout under test, which it can write")
    proof.parent.mkdir(parents=True, exist_ok=True)
    proof.unlink(missing_ok=True)  # only this run's validator fence may speak for it
    return proof


def _within_path(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def cmd_run(args: argparse.Namespace) -> int:
    env, reports = _prepare_environment(args)
    env.pop(FENCE_PROOF_ENV, None)  # the candidate never names, or learns, the proof's path
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    proof = _proof_path(args, out)
    recipe = f"attest-{args.key}"
    fenced = args.key not in parse_keys(args.not_applicable_keys)
    prefix: list[str] = []
    if fenced:
        # Every command of the key, its dry run included, runs in the validator's own fence,
        # and that fence alone writes the proof.
        prefix = fence_prefix(os.getcwd(), proof, args.fence_tmpdir)
        lines = expand(recipe, fenced_dry_run(prefix, env))
    else:
        write_not_applicable_proof(proof)  # the validator's call, before any candidate code
        lines = expand(recipe, lambda name: just_dry_run(name, env))
    junit_expected = bool(pytest_lines(lines))
    if args.count > 1:
        mapped = shard_durations(DURATIONS_SOURCE, SHARD_DURATIONS)
        sys.stdout.write(f"validate_runner: {mapped} test durations mapped\n")
        lines = command_lines(
            lines, shard_arguments(args.count, args.index, SHARD_DURATIONS), key=args.key
        )
        _install_plugin(env)
        steps: list[Sequence[str] | str] = (
            [[*prefix, "sh", "-cu", line] for line in lines] if fenced else list(lines)
        )
        shown = list(lines)
    else:
        steps = [[*prefix, "just", recipe]]
        shown = [f"just {recipe}"]
    where = "in the validator's fence" if fenced else "unfenced (not-applicable)"
    sys.stdout.write(f"== validate_runner: {args.key} shard {args.index}/{args.count}, {where}\n")
    for line in shown:
        sys.stdout.write(f"   {line}\n")
    rc = 0
    started = time.monotonic()
    with (out / "key.log").open("w", encoding="utf-8") as log:
        for step in steps:
            rc = _stream(step, env, log)
            if rc != 0:
                break
    wall = time.monotonic() - started
    keys = junit_case_keys(sorted(reports.glob("pytest-*.xml")))
    write_lines_gz(out / JUNIT_KEYS_FILE, keys)
    _emit(
        args.github_output,
        rc=rc,
        wall_seconds=f"{wall:.3f}",
        junit_expected=str(junit_expected).lower(),
    )
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    env, _ = _prepare_environment(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    lines = command_lines(
        expand(f"attest-{args.key}", just_dry_run), "--collect-only -q", key=args.key
    )
    captured: list[str] = []
    rc = 0
    with (out / "collect.log").open("w", encoding="utf-8") as log:
        for line in lines:
            rc = _stream(line, env, log)
            if rc != 0:
                break
    captured = (out / "collect.log").read_text(encoding="utf-8", errors="replace").splitlines()
    text = "\n".join(captured)
    counts = parse_collected(text)
    ids = collected_ids(text)
    ok = rc == 0 and counts is not None and counts[0] == len(ids)
    selected, deselected = counts if counts else (0, 0)
    write_selection(
        out,
        [junit_key(node) for node in ids],
        key=args.key,
        count=args.count,
        rc=rc,
        ok=ok,
        selected=selected,
        deselected=deselected,
        tree=args.tree,
        sha=args.sha,
    )
    _emit(
        args.github_output,
        collect_rc=rc,
        collect_ok=str(ok).lower(),
        selected=selected,
        deselected=deselected,
        ids=len(ids),
    )
    return 0


def write_selection(
    out: Path,
    keys: Sequence[str],
    *,
    key: str,
    count: int,
    rc: int,
    ok: bool,
    selected: int,
    deselected: int,
    tree: str | None,
    sha: str | None,
) -> None:
    """The ``selection-<key>-of-<count>`` artifact's two files: the collected test ids (JUnit
    keys) and ``selection.json``, the counts and what the collection was taken from."""
    write_lines_gz(out / COLLECT_IDS_FILE, keys)
    document = {
        "schema": SELECTION_SCHEMA,
        "key": key,
        "count": count,
        "rc": rc,
        "ok": ok,
        "selected": selected,
        "deselected": deselected,
        "ids": len(keys),
        "tree": tree,
        "sha": sha,
    }
    text = json.dumps(document, sort_keys=True) + "\n"
    (out / SELECTION_FILE).write_text(text, encoding="utf-8")


def shard_lists(root: Path, key: str, count: int) -> dict[int, list[str] | None]:
    """Each shard's ran test ids from ``root/junit-<key>-<i>-of-<count>/``; None when its list
    is missing or cannot be read (a truncated or non-gzip file is never an empty shard)."""
    shards: dict[int, list[str] | None] = {}
    for index in range(1, count + 1):
        listing = root / f"junit-{key}-{index}-of-{count}" / JUNIT_KEYS_FILE
        try:
            shards[index] = read_lines_gz(listing) if listing.is_file() else None
        except (OSError, EOFError, UnicodeDecodeError):
            shards[index] = None
    return shards


def _count_field(document: Mapping, name: str) -> int | None:
    value = document.get(name)
    return value if type(value) is int and value >= 0 else None


def _selection_problems(
    document: object, *, key: str, count: int, tree: str, sha: str
) -> tuple[list[str], dict]:
    """``(problems, document)`` for a downloaded ``selection.json`` (untrusted data)."""
    if not isinstance(document, dict):
        return [f"{SELECTION_FILE} is missing or not a JSON object"], {}
    problems: list[str] = []
    if document.get("schema") != SELECTION_SCHEMA:
        problems.append(f"{SELECTION_FILE} is not schema {SELECTION_SCHEMA}")
    if document.get("key") != key or document.get("count") != count:
        problems.append(f"{SELECTION_FILE} names another key or shard count")
    if not (_OBJECT_ID.match(tree) and _OBJECT_ID.match(sha)):
        problems.append("--tree and --sha must be the request's object ids")
    elif document.get("tree") != tree or document.get("sha") != sha:
        problems.append(f"{SELECTION_FILE} was not collected from the request's candidate")
    fields = {name: _count_field(document, name) for name in ("selected", "deselected", "ids")}
    bad = sorted(name for name, value in fields.items() if value is None)
    if bad or type(document.get("rc")) is not int:
        problems.append(f"{SELECTION_FILE} has no valid {', '.join(bad or ['rc'])}")
    if document.get("ok") is not True or document.get("rc") != 0:
        problems.append("the collection failed (collect_ok is not true)")
    return problems, document


def partition(
    selection: Path, shards_dir: Path, *, key: str, count: int, tree: str, sha: str
) -> dict:
    """Whether the shards partition the collected selection: the partition check (bh-kw7p2o).

    Data only, fail-closed (module docstring, ``partition``).  ``ok`` only when the selection is
    the request's candidate's, collected cleanly, its count is its id list's length, and the
    shards' ran ids equal the selected ids as multisets (:func:`disjointness`).
    """
    try:
        document: object = json.loads((selection / SELECTION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        document = None
    problems, parsed = _selection_problems(document, key=key, count=count, tree=tree, sha=sha)
    try:
        ids: list[str] | None = read_lines_gz(selection / COLLECT_IDS_FILE)
    except (OSError, EOFError, UnicodeDecodeError):
        ids = None
    if ids is None:
        problems.append(f"{COLLECT_IDS_FILE} is missing or unreadable")
    elif parsed and (parsed.get("selected") != len(ids) or parsed.get("ids") != len(ids)):
        counted = parsed.get("selected")
        problems.append(f"the selection counts {counted!r} tests but lists {len(ids)}")
    shards = disjointness(ids or [], shard_lists(shards_dir, key, count), count=count)
    if ids is not None:
        problems.extend(shards["problems"])
    ok = not problems
    return {
        "ok": ok,
        "problems": problems,
        "selected": parsed.get("selected") if ok else 0,
        "deselected": parsed.get("deselected") if ok else 0,
        "ran": shards["ran"],
        "overlap_examples": shards["overlap_examples"],
        "lost_examples": shards["lost_examples"],
    }


def cmd_partition(args: argparse.Namespace) -> int:
    result = partition(
        Path(args.selection),
        Path(args.shards_dir),
        key=args.key,
        count=args.count,
        tree=args.tree,
        sha=args.sha,
    )
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    _emit(
        args.github_output,
        partitioned=str(result["ok"]).lower(),
        selected=int(result["selected"]),
        deselected=int(result["deselected"]),
    )
    return 0


def cmd_disjoint(args: argparse.Namespace) -> int:
    shards = shard_lists(Path(args.shards_dir), args.key, args.count)
    result = disjointness(read_lines_gz(Path(args.ids)), shards, count=args.count)
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    _emit(args.github_output, disjoint=str(result["ok"]).lower())
    return 0


# ---- a leg-split key's parallel legs (bh-b0sb1d) ------------------------------------------------


def leg_label(key: str, leg: int, legs: int) -> str:
    """``<key>-leg-<leg>-of-<legs>``: the leg job's name and its ``leg-`` artifact's suffix
    (remote_attestation_writer.leg_label, pinned equal by the tests)."""
    return f"{key}-leg-{leg}-of-{legs}"


def recipe_leaves(dry_run_text: str) -> list[str]:
    """The recipe's leaves: its unindented ``just <recipe>`` lines, in order, each once."""
    leaves: list[str] = []
    for raw in dry_run_text.splitlines():
        match = _LEAF.match(raw.rstrip())
        if match and match.group(1) not in leaves:
            leaves.append(match.group(1))
    return leaves


def assign_leaves(leaves: Sequence[str], leg: int, legs: int) -> list[str]:
    """Leg ``leg``'s share (1-based): leaf ``j`` belongs to leg ``j % legs + 1``."""
    return [leaf for pos, leaf in enumerate(leaves) if pos % legs == leg - 1]


def write_leg_shim(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    shim = directory / "just"
    shim.write_text(LEG_SHIM, encoding="utf-8")
    shim.chmod(0o755)
    return shim


def _logged_leaves(path: Path, leaves: Sequence[str]) -> list[str]:
    """The leaves the shim let through, in the order they ran."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    ran = [line[4:] for line in text.splitlines() if line.startswith("ran ")]
    return [name for name in ran if name in leaves]


def cmd_leg(args: argparse.Namespace) -> int:
    if args.key not in parse_keys(args.not_applicable_keys):
        raise RunnerError(
            f"{args.key} is not a key the validator runs unfenced; only such a key runs as legs"
        )
    cache_entries = leg_cache_entries(args.cache_mode, args.cache_entry)
    env, _ = _prepare_environment(args)
    env.pop(FENCE_PROOF_ENV, None)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    recipe = f"attest-{args.key}"
    listings: dict[str, str] = {}

    def dry_run(name: str) -> str:
        if name not in listings:
            listings[name] = just_dry_run(name, env)
        return listings[name]

    if pytest_lines(expand(recipe, dry_run)):
        raise RunnerError(f"{recipe} runs pytest: such a key is sharded by tests, never by legs")
    leaves = recipe_leaves(dry_run(recipe))
    assigned = assign_leaves(leaves, args.leg, args.legs)
    skipped = [leaf for leaf in leaves if leaf not in assigned]
    runs = args.leg == 1 or bool(assigned)
    real_just = shutil.which("just", path=env.get("PATH"))
    if real_just is None:
        raise RunnerError("just is not on PATH")
    sys.stdout.write(
        f"== validate_runner: {args.key} leg {args.leg}/{args.legs}, unfenced (not-applicable)\n"
        f"   leaves: {' '.join(leaves) or '(none)'}\n"
        f"   this leg: {' '.join(assigned) or '(none)'}"
        f"{'' if runs else ' -- nothing to run'}\n"
    )
    leaf_log = out / LEAF_LOG
    leaf_log.unlink(missing_ok=True)
    rc = 0
    started = time.monotonic()
    with (out / KEY_LOG).open("w", encoding="utf-8") as log:
        log.write(f"leg {args.leg}/{args.legs} of {args.key}: {' '.join(assigned) or '(none)'}\n")
        if runs:
            shim = write_leg_shim(out / "shim")
            leg_env = dict(env)
            leg_env.update(
                {
                    "PATH": os.pathsep.join(filter(None, [str(shim.parent), env.get("PATH", "")])),
                    "BH_VALIDATE_LEG_PATH": env.get("PATH", ""),
                    "BH_VALIDATE_LEG_SKIP": " ".join(skipped),
                    "BH_VALIDATE_REAL_JUST": real_just,
                    "BH_VALIDATE_LEG_LOG": str(leaf_log.resolve()),
                }
            )
            rc = _stream([real_just, recipe], leg_env, log)
    wall = time.monotonic() - started
    document = {
        "schema": LEG_SCHEMA,
        "key": args.key,
        "leg": args.leg,
        "legs": args.legs,
        "leaves": leaves,
        "assigned": assigned,
        "ran": _logged_leaves(leaf_log, leaves),
        "rc": rc,
        "wall_seconds": round(wall, 3),
        "junit_expected": False,
        "cache_mode": args.cache_mode,
        "cache_entries": cache_entries,
        "tree": args.tree,
        "sha": args.sha,
    }
    (out / LEG_FILE).write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    _emit(args.github_output, rc=rc, wall_seconds=f"{wall:.3f}")
    return 0


def _leg_problems(document: object, *, key: str, leg: int, legs: int, tree: str, sha: str) -> list:
    label = leg_label(key, leg, legs)
    if not isinstance(document, dict) or document.get("schema") != LEG_SCHEMA:
        return [f"{label}: {LEG_FILE} is not a leg document"]
    found: list[str] = []
    if (document.get("key"), document.get("leg"), document.get("legs")) != (key, leg, legs):
        found.append(f"{label}: the leg document names another key or leg")
    if document.get("tree") != tree or document.get("sha") != sha:
        found.append(f"{label}: the leg document does not name the candidate tree and commit")
    for field in ("leaves", "assigned", "ran"):
        value = document.get(field)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            found.append(f"{label}: {field} is not a list of recipe names")
    rc = document.get("rc")
    if isinstance(rc, bool) or not isinstance(rc, int):
        found.append(f"{label}: rc is not an exit code")
    wall = document.get("wall_seconds")
    if isinstance(wall, bool) or not isinstance(wall, (int, float)) or wall < 0:
        found.append(f"{label}: wall_seconds is not a duration")
    if document.get("junit_expected") is not False:
        found.append(f"{label}: a leg-split key never expects JUnit")
    mode = document.get("cache_mode")
    if mode not in LEG_CACHE_MODES:
        found.append(f"{label}: cache_mode is not one of {', '.join(LEG_CACHE_MODES)}")
    entries = document.get("cache_entries", [])
    prefix = f"bh-validate-{label}-"
    if mode == "restore-verified":
        if not (
            isinstance(entries, list)
            and len(entries) == 1
            and isinstance(entries[0], dict)
            and set(entries[0]) == {"key", "exact", "manifest_sha256"}
            and entries[0]["exact"] is True
            and _CACHE_ENTRY.match(f"{entries[0]['key']}={entries[0]['manifest_sha256']}")
            and str(entries[0]["key"]).startswith(prefix)
        ):
            found.append(f"{label}: a restore-verified leg names no exact entry of its own key")
    elif entries != []:
        found.append(f"{label}: only a restore-verified leg names cache entries")
    return found


def legs_report(legs_dir: Path, *, key: str, legs: int, tree: str, sha: str) -> dict:
    """Fold a key's N leg documents into its one result (``legs-combine``); data only."""
    problems: list[str] = []
    valid: dict[int, dict] = {}
    for leg in range(1, legs + 1):
        label = leg_label(key, leg, legs)
        path = legs_dir / f"leg-{label}" / LEG_FILE
        if not path.is_file() or path.is_symlink():
            problems.append(f"{label}: no {LEG_FILE} (the leg's artifact is missing)")
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            problems.append(f"{label}: {LEG_FILE} is unreadable")
            continue
        found = _leg_problems(document, key=key, leg=leg, legs=legs, tree=tree, sha=sha)
        problems.extend(found)
        if not found:
            valid[leg] = document
    leaf_lists = {tuple(document["leaves"]) for document in valid.values()}
    if len(leaf_lists) > 1:
        problems.append(f"{key}: the legs disagree on the recipe's leaves")
    for leg, document in sorted(valid.items()):
        if document["assigned"] != assign_leaves(document["leaves"], leg, legs):
            problems.append(f"{leg_label(key, leg, legs)}: its share is not the index rule's")
    failed = [(leg, valid[leg]["rc"]) for leg in sorted(valid) if valid[leg]["rc"] != 0]
    if failed:
        rc: int | None = failed[0][1]
    elif problems:
        rc = None
    else:
        rc = 0
    modes = {document["cache_mode"] for document in valid.values()}
    mode = next(
        (m for m in ("restore-unverified", "save", "restore-verified") if m in modes), "none"
    )
    entries = (
        [e for leg in sorted(valid) for e in valid[leg].get("cache_entries", [])]
        if mode == "restore-verified"
        else []
    )
    return {
        "key": key,
        "legs": legs,
        "rc": rc,
        "ok": rc == 0 and not problems,
        "failed_legs": [leg for leg, _ in failed],
        "problems": problems,
        "leaves": list(next(iter(leaf_lists))) if len(leaf_lists) == 1 else None,
        "ran": {str(leg): valid[leg]["ran"] for leg in sorted(valid)},
        "wall_seconds": max((float(d["wall_seconds"]) for d in valid.values()), default=0.0),
        "cache_mode": mode,
        "cache_entries": entries,
    }


def leg_cache_entries(mode: str, entry: str | None) -> list[dict]:
    """A leg document's ``cache_entries``: the one verified entry of a ``restore-verified``
    leg (``KEY=MANIFEST_SHA256``), none for any other mode."""
    if mode != "restore-verified":
        if entry:
            raise RunnerError("--cache-entry goes with --cache-mode restore-verified only")
        return []
    match = _CACHE_ENTRY.match(entry or "")
    if match is None:
        raise RunnerError("restore-verified needs --cache-entry <cache key>=<manifest sha256>")
    return [{"key": match["key"], "exact": True, "manifest_sha256": match["manifest"]}]


def cmd_legs_combine(args: argparse.Namespace) -> int:
    if args.key not in parse_keys(args.not_applicable_keys):
        raise RunnerError(f"{args.key} is not a key the validator runs unfenced; it has no legs")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    legs_dir = Path(args.legs_dir)
    report = legs_report(legs_dir, key=args.key, legs=args.legs, tree=args.tree, sha=args.sha)
    (out / LEGS_FILE).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    cache = {"mode": report["cache_mode"], "entries": report["cache_entries"]}
    (out / LEGS_CACHE_FILE).write_text(json.dumps(cache, sort_keys=True) + "\n")
    with (out / KEY_LOG).open("w", encoding="utf-8") as log:
        for leg in range(1, args.legs + 1):
            label = leg_label(args.key, leg, args.legs)
            source = legs_dir / f"leg-{label}" / KEY_LOG
            log.write(f"===== {label} =====\n")
            if source.is_file() and not source.is_symlink():
                log.write(source.read_text(encoding="utf-8", errors="replace"))
            else:
                log.write("(no log)\n")
    if args.proof:
        proof = Path(args.proof)
        proof.parent.mkdir(parents=True, exist_ok=True)
        write_not_applicable_proof(proof)  # the validator's call: legs run unfenced
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    _emit(
        args.github_output,
        rc="" if report["rc"] is None else report["rc"],
        wall_seconds=f"{report['wall_seconds']:.3f}",
        cache_mode=report["cache_mode"],
        legs_ok=str(report["ok"]).lower(),
    )
    return 0


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rustc_version(checkout: Path) -> str:
    try:
        done = subprocess.run(
            ["rustc", "-vV"],  # noqa: S607
            cwd=checkout,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "rustc: unavailable"
    return done.stdout if done.returncode == 0 else "rustc: unavailable"


TOOLCHAIN_FILES = ("rust-toolchain.toml", "rust-toolchain", "rustfmt-nightly.toml")
#: The compile cache's paths, in order: the legs' exact-key restore (validate-dispatch.yml) and
#: the seed's save (validate-seed.yml) name exactly these, and ``content-digest`` digests them.
#: actions/cache derives an entry's version from this list, so a seed saved under another list
#: is never found by a leg's restore.  tests/test_validate_seed.py pins both workflows to it.
COMPILE_CACHE_PATHS = (
    "candidate/target",
    "~/.cargo/registry/index",
    "~/.cargo/registry/cache",
    "~/.cargo/git/db",
)


def compile_cache_digests(checkout: Path, *, rustc_version: str) -> tuple[str, str] | None:
    """``(toolchain_digest, lock_digest)``, 64 hex each, or None without a ``Cargo.lock``.

    The toolchain digest covers ``rustc -vV`` and the toolchain files; the lock digest is the
    sha256 of ``Cargo.lock``.  The cache key carries their first 24 hex digits; the seed manifest
    carries them whole (trust ADR Amendment LC, LC.1)."""
    lock = checkout / "Cargo.lock"
    if not lock.is_file() or lock.is_symlink():
        return None
    parts = [f"rustc\0{rustc_version}"]
    for name in TOOLCHAIN_FILES:
        path = checkout / name
        if path.is_file() and not path.is_symlink():
            parts.append(f"{name}\0{_sha256_hex(path.read_bytes())}")
    return _sha256_hex("\n".join(parts).encode()), _sha256_hex(lock.read_bytes())


def compile_cache_key(
    checkout: Path,
    *,
    key: str,
    leg: int,
    legs: int,
    rustc_version: str,
    os_name: str,
    arch: str,
) -> str | None:
    """The exact cache key of one leg's compile cache, or None without a ``Cargo.lock``."""
    digests = compile_cache_digests(checkout, rustc_version=rustc_version)
    if digests is None:
        return None
    toolchain, lock = digests
    return (
        f"bh-validate-{leg_label(key, leg, legs)}-{os_name}-{arch}"
        f"-toolchain-{toolchain[:24]}-lock-{lock[:24]}"
    ).lower()


def cmd_cache_key(args: argparse.Namespace) -> int:
    checkout = Path(args.checkout)
    rustc_version = _rustc_version(checkout)
    cache_key = compile_cache_key(
        checkout,
        key=args.key,
        leg=args.leg,
        legs=args.legs,
        rustc_version=rustc_version,
        os_name=os.environ.get("RUNNER_OS", "unknown"),
        arch=os.environ.get("RUNNER_ARCH", "unknown"),
    )
    digests = compile_cache_digests(checkout, rustc_version=rustc_version) or ("", "")
    _emit(
        args.github_output,
        cache_key=cache_key or "",
        enabled=str(cache_key is not None).lower(),
        toolchain_digest=digests[0],
        lock_digest=digests[1],
    )
    return 0


CONTENT_DIGEST_HEADER = b"bh-validate-content-v1\n"
_READ_CHUNK = 1 << 20


class ContentDigest(NamedTuple):
    """The content digest, and the regular files it covers and their bytes (for the log)."""

    digest: str
    files: int
    size: int


def _content_root(path: str, base: Path, home: Path) -> Path:
    if path == "~" or path.startswith("~/"):
        return home / path[2:]
    candidate = Path(path)
    return candidate if candidate.is_absolute() else base / candidate


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_READ_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _content_lines(root: Path) -> tuple[list[tuple[bytes, bytes]], int, int]:
    """Every entry under ``root`` as ``(relative path bytes, line)``; never follows a symlink."""
    lines: list[tuple[bytes, bytes]] = []
    files = size = 0
    pending = [(root, b"")]
    while pending:
        directory, prefix = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                rel = prefix + os.fsencode(entry.name)
                if b"\n" in rel:
                    raise RunnerError(f"content-digest: a path holds a newline: {rel!r}")
                st = entry.stat(follow_symlinks=False)
                mode = st.st_mode
                if stat.S_ISLNK(mode):
                    target = os.fsencode(os.readlink(entry.path))
                    lines.append((rel, b"l\0" + rel + b"\0" + _sha256_hex(target).encode()))
                elif stat.S_ISDIR(mode):
                    lines.append((rel, b"d\0" + rel))
                    pending.append((Path(entry.path), rel + b"/"))
                elif stat.S_ISREG(mode):
                    fields = [
                        b"x" if mode & stat.S_IXUSR else b"-",
                        str(st.st_size).encode(),
                        str(st.st_mtime_ns // 1_000_000_000).encode(),
                        _file_sha256(Path(entry.path)).encode(),
                    ]
                    lines.append((rel, b"\0".join([b"f", rel, *fields])))
                    files += 1
                    size += st.st_size
                else:
                    raise RunnerError(f"content-digest: not a file, directory or symlink: {rel!r}")
    lines.sort(key=lambda item: item[0])
    return lines, files, size


def content_digest(paths: Sequence[str], *, base: Path, home: Path) -> ContentDigest:
    """The content digest of ``paths`` (``content-digest`` above); RunnerError when refused."""
    if not paths:
        raise RunnerError("content-digest: at least one --path is required")
    if len(set(paths)) != len(paths):
        raise RunnerError("content-digest: a --path is named twice")
    digest = hashlib.sha256(CONTENT_DIGEST_HEADER)
    files = size = 0
    for path in paths:
        if not path or "\n" in path or "\0" in path:
            raise RunnerError(f"content-digest: not a usable path: {path!r}")
        root = _content_root(path, base, home)
        label = path.encode()
        if root.is_symlink():
            raise RunnerError(f"content-digest: {path} is a symlink; a root must be a directory")
        if not root.exists():
            digest.update(b"root\0" + label + b"\0absent\n")
            continue
        if not root.is_dir():
            raise RunnerError(f"content-digest: {path} is not a directory")
        digest.update(b"root\0" + label + b"\0dir\n")
        lines, root_files, root_size = _content_lines(root)
        for _, line in lines:
            digest.update(line + b"\n")
        files += root_files
        size += root_size
    return ContentDigest(digest.hexdigest(), files, size)


def cmd_content_digest(args: argparse.Namespace) -> int:
    base = Path(args.base) if args.base else Path.cwd()
    result = content_digest(args.path, base=base, home=Path.home())
    _emit(args.github_output, content_digest=result.digest, files=result.files, bytes=result.size)
    return 0


def cmd_fence(args: argparse.Namespace) -> int:
    """Run ``args.command`` in the validator's fence; its exit status, 125 when none is built."""
    port = load_isolation_port()
    checkout = os.path.abspath(args.checkout)
    profiles = Path(__file__).resolve().with_name(ISOLATION_PROFILES)
    try:
        profile = port.profile_named(str(profiles), FENCE_PROFILE)
        env = port.apply_env_policy(profile, os.environ)
        env.pop(FENCE_PROOF_ENV, None)  # the command never learns where the proof goes
        # bwrap or nothing: an explicit selection never degrades to an unfenced run.
        selection = {k: v for k, v in env.items() if k != port.HERMETIC_ENV}
        selection[port.ISOLATION_ENV] = "bwrap"
        runner = port.select_runner(selection, checkout)
        spec = port.IsolationSpec(
            tuple(args.command),
            checkout,
            profile,
            env,
            args.tmpdir,
            os.path.abspath(args.proof) if args.proof else "",
            cache_locality=False,
            share_network=args.share_network,
            masked=host_escape_sockets(),
            private_run=True,
            new_session=True,
        )
        return runner.run(spec)
    except port.IsolationError as exc:
        sys.stderr.write(f"validate_runner: fence: {type(exc).__name__}: {exc}\n")
        return port.FRONT_DOOR_EXIT


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="validate_runner.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="subcommand", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--key", required=True)
        p.add_argument("--out")
        p.add_argument("--github-output", help="file to append name=value outputs to")
        p.add_argument("--tmpdir", default=DEFAULT_TMPDIR)

    run = sub.add_parser("run", help="run one key or one shard of it")
    common(run)
    run.add_argument("--index", type=int, required=True)
    run.add_argument("--count", type=int, required=True)
    run.add_argument("--proof", help="the fence proof file (default: --out/fence-proof.json)")
    run.add_argument(
        "--not-applicable-keys",
        default="",
        help="keys the validator runs unfenced (comma or space separated); every other is fenced",
    )
    run.add_argument("--fence-tmpdir", default=FENCE_TMPDIR, help=argparse.SUPPRESS)
    run.set_defaults(run=cmd_run)

    coll = sub.add_parser("collect", help="collect a sharded key's full selection")
    common(coll)
    coll.add_argument("--count", type=int, required=True)
    coll.add_argument("--tree", help="the tree the job measured, recorded in the selection")
    coll.add_argument("--sha", help="the commit the job measured, recorded in the selection")
    coll.set_defaults(run=cmd_collect)

    par = sub.add_parser("partition", help="check the shards partition a collected selection")
    par.add_argument("--key", required=True)
    par.add_argument("--count", type=int, required=True)
    par.add_argument("--shards-dir", required=True, help="the downloaded junit-<key>-* artifacts")
    par.add_argument("--selection", required=True, help="the downloaded selection artifact")
    par.add_argument("--tree", required=True, help="the request's tree")
    par.add_argument("--sha", required=True, help="the request's commit")
    par.add_argument("--github-output")
    par.set_defaults(run=cmd_partition)

    dis = sub.add_parser("disjoint", help="prove the shards partition the full selection")
    dis.add_argument("--key", required=True)
    dis.add_argument("--count", type=int, required=True)
    dis.add_argument("--shards-dir", required=True)
    dis.add_argument("--ids", required=True)
    dis.add_argument("--github-output")
    dis.set_defaults(run=cmd_disjoint)

    leg = sub.add_parser("leg", help="run one parallel leg of a leg-split key")
    common(leg)
    leg.add_argument("--leg", type=int, required=True)
    leg.add_argument("--legs", type=int, required=True)
    leg.add_argument("--tree", help="the tree the job measured, recorded in the leg document")
    leg.add_argument("--sha", help="the commit the job measured, recorded in the leg document")
    leg.add_argument("--cache-mode", default="none", choices=LEG_CACHE_MODES)
    leg.add_argument("--cache-entry", help="KEY=MANIFEST_SHA256 of a restore-verified leg")
    leg.add_argument("--not-applicable-keys", default="", help="keys the validator runs unfenced")
    leg.set_defaults(run=cmd_leg)

    comb = sub.add_parser("legs-combine", help="fold a key's legs into its one result")
    comb.add_argument("--key", required=True)
    comb.add_argument("--legs", type=int, required=True)
    comb.add_argument("--legs-dir", required=True, help="the downloaded leg-<key>-* artifacts")
    comb.add_argument("--tree", required=True, help="the request's tree")
    comb.add_argument("--sha", required=True, help="the request's commit")
    comb.add_argument("--out", required=True)
    comb.add_argument("--proof", help="write the validator's not-applicable proof here")
    comb.add_argument("--not-applicable-keys", default="", help="keys the validator runs unfenced")
    comb.add_argument("--github-output")
    comb.set_defaults(run=cmd_legs_combine)

    ck = sub.add_parser("cache-key", help="the opt-in compile cache's exact key for one leg")
    ck.add_argument("--key", required=True)
    ck.add_argument("--leg", type=int, required=True)
    ck.add_argument("--legs", type=int, required=True)
    ck.add_argument("--checkout", required=True, help="the candidate's checkout (data only)")
    ck.add_argument("--github-output")
    ck.set_defaults(run=cmd_cache_key)

    cd = sub.add_parser("content-digest", help="the compile cache paths' content digest")
    cd.add_argument("--path", action="append", required=True, help="a cache path, in order")
    cd.add_argument("--base", help="the directory relative paths are under (default: cwd)")
    cd.add_argument("--github-output")
    cd.set_defaults(run=cmd_content_digest)

    fen = sub.add_parser("fence", help="run a command in the validator's own fence")
    fen.add_argument("--checkout", required=True, help="the checkout under test")
    fen.add_argument("--proof", help="record the fence proof here (outside the fence)")
    fen.add_argument("--tmpdir", default=FENCE_TMPDIR, help="the scratch root's parent")
    fen.add_argument("--share-network", action="store_true", help="a download containment")
    fen.add_argument("command", nargs=argparse.REMAINDER)
    fen.set_defaults(run=cmd_fence)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.subcommand == "fence":
        command = list(args.command)
        if command[:1] == ["--"]:
            command = command[1:]
        if not command:
            sys.stderr.write("validate_runner: fence needs -- and a command\n")
            return 2
        args.command = command
    elif args.subcommand == "content-digest":
        pass
    elif args.subcommand in ("disjoint", "partition"):
        if args.count < 1:
            sys.stderr.write("validate_runner: a positive --count is required\n")
            return 2
    elif args.subcommand in ("leg", "legs-combine", "cache-key"):
        if args.legs < 2 or (args.subcommand != "legs-combine" and not 1 <= args.leg <= args.legs):
            sys.stderr.write("validate_runner: --legs must be 2 or more and --leg within it\n")
            return 2
        if args.subcommand == "leg" and not args.out:
            sys.stderr.write("validate_runner: --out is required\n")
            return 2
    elif args.count < 1 or not args.out:
        sys.stderr.write("validate_runner: --out and a positive --count are required\n")
        return 2
    if args.subcommand == "run" and not 1 <= args.index <= args.count:
        sys.stderr.write("validate_runner: --index must be within 1..--count\n")
        return 2
    try:
        return args.run(args)
    except RunnerError as exc:
        sys.stderr.write(f"validate_runner: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
