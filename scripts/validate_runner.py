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

``collect --key K --count N --out DIR [--github-output FILE]``
    The same expanded lines with ``--collect-only -q`` appended to the pytest line: the key's
    full selection.  Writes ``DIR/collect-ids.txt.gz`` and the outputs ``collect_rc=``,
    ``selected=``, ``deselected=`` and ``ids=``.

``disjoint --key K --count N --shards-dir DIR --ids FILE [--github-output FILE]``
    Compares the multiset of test ids the shards' JUnit reports ran (``DIR/junit-<key>-<i>-of-<N>/
    junit-keys.txt.gz``) with the full selection (``--ids``).  Any overlap, loss or surprise
    makes ``disjoint=false``.  This is the proof the contract leaves to the workflow: the
    contract reconciles counts only.
"""

from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

PYTEST_LINE_MARKER = "scripts/pytest_with_report.py"
#: ``just <recipe>`` (a bare recipe call) is expanded; any other line is a command.
_JUST_CALL = re.compile(r"^just ([A-Za-z0-9_-]+)$")
#: ``<selected>/<total> tests collected (<deselected> deselected)``; both parts are optional.
_COLLECTED = re.compile(r"(\d+)(?:/(\d+))? tests? collected(?: \((\d+) deselected\))?")
_NODE_ID = re.compile(r"^[^\s:]+\.py::.+$")
_PLUGIN_NAME = "validate_shard_plugin"
JUNIT_KEYS_FILE = "junit-keys.txt.gz"
COLLECT_IDS_FILE = "collect-ids.txt.gz"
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
    write_lines_gz(out / COLLECT_IDS_FILE, [junit_key(node) for node in ids])
    ok = rc == 0 and counts is not None and counts[0] == len(ids)
    selected, deselected = counts if counts else (0, 0)
    _emit(
        args.github_output,
        collect_rc=rc,
        collect_ok=str(ok).lower(),
        selected=selected,
        deselected=deselected,
        ids=len(ids),
    )
    return 0


def cmd_disjoint(args: argparse.Namespace) -> int:
    root = Path(args.shards_dir)
    shards: dict[int, list[str] | None] = {}
    for index in range(1, args.count + 1):
        listing = root / f"junit-{args.key}-{index}-of-{args.count}" / JUNIT_KEYS_FILE
        shards[index] = read_lines_gz(listing) if listing.is_file() else None
    result = disjointness(read_lines_gz(Path(args.ids)), shards, count=args.count)
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    _emit(args.github_output, disjoint=str(result["ok"]).lower())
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
    coll.set_defaults(run=cmd_collect)

    dis = sub.add_parser("disjoint", help="prove the shards partition the full selection")
    dis.add_argument("--key", required=True)
    dis.add_argument("--count", type=int, required=True)
    dis.add_argument("--shards-dir", required=True)
    dis.add_argument("--ids", required=True)
    dis.add_argument("--github-output")
    dis.set_defaults(run=cmd_disjoint)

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
    elif args.subcommand != "disjoint" and (args.count < 1 or not args.out):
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
