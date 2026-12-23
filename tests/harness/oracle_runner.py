"""Replay-oracle runner: parallel replay with per-case fixture copies, and the release drift check
(bh-0clmey).

ADR ``rust-front-end-python-payload-adr.md`` Decision 9 (rules 3, 4 and 6). Each case cost 4-6 s
serially in ``bh-y2pzwq``, so the corpus is replayed in parallel before it grows. This module owns
the RUNNER and the DRIFT CHECK; the case format, normalizers, kinds and dumpers are the sibling
``oracle_*`` modules and are only called, never changed.

PER-CASE FIXTURES. A ``FixtureFactory`` builds one fixture per case, in a directory of its own
(``case_dir``). It returns a ``CaseFixture``: the runner, the effects dumper bound to THAT fixture,
and the ``roots`` it claims (at least ``bh_home``; also a bd store, a git repo, ...). Nothing is
shared between parallel cases: every claimed root must resolve inside the case's own directory, so
a symlinked store or a ``BH_HOME`` pointing elsewhere is refused (``IsolationError``) and the case
FAILS. ``copy_template`` is the usual way to build one: it copies a template tree and refuses the
sharing that a copy can hide (a symlink out of the tree, git ``objects/info/alternates``). The
runner never touches ``os.environ``: a fixture carries its environment inside its own runner, which
is what makes threads safe (a ``World`` patches the process environment and is NOT usable here).

DETERMINISM. Cases are replayed in sorted ``<operation>/<case>`` order and the results are merged
in that order, so the verdict of ``-j1`` and ``-jN`` is the same text. ``replay_case`` is called
per case, so the dumpers' ``before_run`` runs after the fixture is built and before the run, as it
does when recording.

ISOLATION IS ONLY AS STRONG AS THE ROOTS A FACTORY CLAIMS: the runner checks what is claimed
(``roots``) and cannot see a port, a store or a path the factory leaves unclaimed. The CLI's own
factory also gives each case its own ``TMPDIR``.

NOTHING VACUOUS. A missing corpus, an operation without recordings, an empty case set, a fixture
that would not start and a case that raised are failures (rule 4), never "nothing to check".

DRIFT (rule 6). ``drift_check`` replays the recorded cases of every NATIVE-OWNED operation against
the Python implementation of THIS tree. A case that differs means Python changed and the port has
not followed: the verdict is FAILED and names the operation. The escape is an audit entry in the
ownership file (``python_audit``), which takes the operation out of the check and is named on the
verdict's first line (rule 3). The ownership file format::

    {"native": ["config.get"],
     "python_audit": {"hive.context": {"reason": "...", "by": "..."}}}

INTERIM TABLE. ``tests/oracle/native-owned.json`` is an interim ownership table: ``bh-fplzbl``
takes it over and replaces ``python_audit`` with its append-only audit log and gate. Until then,
REMOVING an operation from ``native`` silently drops it from the check (only review notices), and
an empty ``native`` list passes with the first-line flag ``drift:no-native-operations``.

``python3 tests/harness/oracle_runner.py drift --corpus DIR --owners FILE [-j N]
[--templates DIR]`` is the gate ``just check-oracle-drift`` runs before ``just bump``. The fixture
of each case is the one its entry records (``oracle_corpus.corpus_fixture_factory``).

NATIVE REPLAY (rules 1 and 4, bh-kuaoyd). ``replay --bh PATH [--bh-env NAME=VALUE]...
[--only OP]...`` replays the recorded cases against another ``bh`` than this environment's console
script: the built native shim. Each case still runs in the world its entry records, with the
environment built from scratch; ``--bh-env`` adds a variable to it (a debug shim needs
``BH_SHIM_DEV_CHECKOUT`` to find the payload it delegates to), set through ``env(1)`` in front of
the shim. ``--only`` limits the run to the named operations; an operation with no recordings, a
``--bh`` that is not an executable file and a malformed ``--bh-env`` fail. After the verdict it
prints ``replayed <operation>: N`` for every operation it replayed.
``crates/beadhive/tests/native_replay.rs`` runs it, fenced, ONCE over every native-owned operation
from ``cargo test``, and holds each operation to its recorded count with those lines.

ONE RUN, MANY OPERATIONS (bh-pxwg1m). The CLI builds every template its cases record BEFORE the
cases start, concurrently (``TemplateCache.prewarm``), and reads ``bd --version`` / ``git
--version`` once per run; a template or a tool that changed still fails each of its cases by name.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from harness import oracle_cases as oc
from harness.isolation_port import isolation
from harness.oracle_errors import OracleError

#: Modest on purpose: every case already spawns real processes.
DEFAULT_JOBS_CAP = 4
OWNERS_KEY = "native"
AUDIT_KEY = "python_audit"
AUDIT_FIELDS = ("reason", "by")
REQUIRED_ROOT = "bh_home"
NO_NATIVE_FLAG = "drift:no-native-operations"
#: Prefix of the per-operation count lines ``replay`` prints after its verdict.
REPLAYED_PREFIX = "replayed "
#: Problem texts of a case that did not run to a comparison (not drift).
UNRUN_MARKERS = (": could not run:", ": fixture cleanup failed:")


class IsolationError(OracleError):
    """A fixture shares state with something outside its own case directory."""


class OwnershipError(OracleError):
    """The ownership file is missing, unreadable or inconsistent."""


@dataclass
class CaseFixture:
    """One case's private world. ``roots`` maps a role (``bh_home``, ``repo``, ``store``) to the
    path the fixture claims; ``cleanup`` stops anything the fixture started."""

    runner: oc.Runner
    roots: Mapping[str, Path]
    dumper: oc.EffectsDumper | None = None
    cleanup: Callable[[], None] | None = None


#: ``factory(case_dir, operation, case_name) -> CaseFixture``; ``case_dir`` exists and is empty.
FixtureFactory = Callable[[Path, str, str], CaseFixture]


@dataclass
class RunResult:
    """The merged verdict plus each case's own, in replay order."""

    report: oc.Report
    cases: list[tuple[str, str, oc.Report]] = field(default_factory=list)


# --- isolation ---------------------------------------------------------------------------------


def default_jobs() -> int:
    """Modest: at most half the CPUs, at most ``DEFAULT_JOBS_CAP``; ``BH_GRANT_CPUS`` (the CPUs
    this validation key was granted) replaces the CPU count when it is a positive integer."""
    granted = os.environ.get("BH_GRANT_CPUS", "")
    cpus = int(granted) if granted.isdecimal() and int(granted) > 0 else (os.cpu_count() or 2)
    return max(1, min(DEFAULT_JOBS_CAP, cpus // 2))


def _inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def check_isolation(case_dir: Path, roots: Mapping[str, Path]) -> None:
    """Every claimed root resolves inside ``case_dir`` (symlinks followed); ``bh_home`` is one."""
    if REQUIRED_ROOT not in roots:
        raise IsolationError(f"{case_dir.name}: the fixture claims no {REQUIRED_ROOT}")
    own = case_dir.resolve()
    for role, path in roots.items():
        real = Path(path).resolve()
        if not _inside(real, own):
            raise IsolationError(f"{case_dir.name}: {role} {real} is outside the case directory")


def copy_template(template: Path, dest: Path) -> Path:
    """Copy ``template`` to ``dest`` as an independent tree.

    Refused: a symlink that resolves outside the copy (a shared store behind a link) and a git
    ``objects/info/alternates`` file (a shared object store).
    """
    if not template.is_dir():
        raise OracleError(f"fixture template {template} is not a directory")
    shutil.copytree(template, dest, symlinks=True)
    root = dest.resolve()
    for path in sorted(dest.rglob("*")):
        if path.is_symlink() and not _inside(path.resolve(), root):
            raise IsolationError(f"{path} links outside the fixture copy")
        if path.name == ".git" and path.is_file():
            raise IsolationError(f"{path} is a gitdir file pointing at a repository elsewhere")
        if path.name == "commondir" and path.is_file():
            raise IsolationError(f"{path} shares another repository's common directory")
        if path.name == "alternates" and path.parent.name == "info":
            raise IsolationError(f"{path} shares a git object store with another repository")
    return dest


# --- parallel replay ---------------------------------------------------------------------------


def _label(operation: str, name: str) -> str:
    return f"{operation}/{name}"


def _case_names(folder: Path) -> list[str]:
    cases = oc._read_index(folder).get("cases", {})
    return sorted(cases) if isinstance(cases, dict) else []


def _replay_one(
    folder: Path,
    name: str,
    case_dir: Path,
    factory: FixtureFactory,
    allow_minor_mismatch: bool,
) -> oc.Report:
    label = _label(folder.name, name)
    fixture: CaseFixture | None = None
    report = oc.Report()
    try:
        try:
            case_dir.mkdir(parents=True)
            fixture = factory(case_dir, folder.name, name)
            check_isolation(case_dir, fixture.roots)
            report = oc.replay_case(
                folder,
                name,
                fixture.runner,
                effects_dumper=fixture.dumper,
                allow_minor_mismatch=allow_minor_mismatch,
            )
        except Exception as exc:  # a case that cannot run FAILS (rule 4); it never crashes the run
            report.problems.append(f"{label}: could not run: {type(exc).__name__}: {exc}")
    finally:
        if fixture is not None and fixture.cleanup is not None:
            try:
                fixture.cleanup()
            except Exception as exc:
                report.problems.append(f"{label}: fixture cleanup failed: {exc}")
    return report


def replay_parallel(
    corpus: Path,
    factory: FixtureFactory,
    *,
    jobs: int | None = None,
    operations: Sequence[str] | None = None,
    allow_minor_mismatch: bool = False,
    work_dir: Path | None = None,
) -> RunResult:
    """Replay every case of ``corpus`` (or of ``operations``) with ``jobs`` workers.

    The corpus is digest-verified FIRST, serially; a failure there returns before anything runs.
    The merged report equals the one a ``jobs=1`` run gives.
    """
    jobs = default_jobs() if jobs is None else jobs
    if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs < 1:
        raise OracleError(f"jobs must be a positive integer, got {jobs!r}")
    result = RunResult(oc.Report())
    report = result.report
    if not corpus.is_dir():
        report.problems.append(f"{corpus}: corpus root is not a directory")
        return result
    folders = {p.name: p for p in sorted(corpus.iterdir()) if p.is_dir()}
    if operations is not None:
        for op in sorted(set(operations) - set(folders)):
            report.problems.append(f"{op}: no recorded cases (a check that cannot run fails)")
        folders = {n: f for n, f in folders.items() if n in set(operations)}
    elif not folders:
        report.problems.append(f"{corpus}: corpus has no operation folders")
    for folder in folders.values():
        oc.verify_folder(
            folder, report, allow_minor_mismatch=allow_minor_mismatch, note_normalizers=False
        )
    if not report.ok:
        return result
    tasks = [(folder, name) for folder in folders.values() for name in _case_names(folder)]
    if not tasks:
        report.problems.append(f"{corpus}: no cases to replay")
        return result

    def run_all(base: Path) -> list[oc.Report]:
        def one(item: tuple[int, tuple[Path, str]]) -> oc.Report:
            index, (folder, name) = item
            return _replay_one(folder, name, base / f"{index:05d}", factory, allow_minor_mismatch)

        with ThreadPoolExecutor(max_workers=jobs) as pool:
            return list(pool.map(one, enumerate(tasks)))

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        reports = run_all(work_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="oracle-run-") as tmp:
            reports = run_all(Path(tmp))
    for (folder, name), case_report in zip(tasks, reports, strict=True):
        result.cases.append((folder.name, name, case_report))
        report.problems.extend(case_report.problems)
        for flag_name in case_report.flag_names:
            report.flag(flag_name)
        report.flags.extend(case_report.flags)
    report.checked = len(tasks)
    return result


# --- ownership and drift -----------------------------------------------------------------------


@dataclass(frozen=True)
class Ownership:
    native: tuple[str, ...]
    audit: Mapping[str, Mapping[str, str]]


def load_ownership(
    path: Path, *, wire_release: str | None = None, wire_root: Path = oc.WIRE_ROOT
) -> Ownership:
    """Read the ownership file. Missing, unreadable, malformed or naming an operation that is not in
    the wire catalog is an ``OwnershipError`` (a check that cannot run fails)."""
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise OwnershipError(f"{path}: cannot read the ownership file: {exc}") from exc
    if not isinstance(data, dict) or set(data) - {OWNERS_KEY, AUDIT_KEY}:
        raise OwnershipError(f"{path}: expected an object with {OWNERS_KEY!r} and {AUDIT_KEY!r}")
    native = data.get(OWNERS_KEY)
    audit = data.get(AUDIT_KEY, {})
    if not isinstance(native, list) or not all(isinstance(o, str) for o in native):
        raise OwnershipError(f"{path}: {OWNERS_KEY!r} must be a list of operation names")
    if not isinstance(audit, dict):
        raise OwnershipError(f"{path}: {AUDIT_KEY!r} must map operations to audit entries")
    for op, entry in audit.items():
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(f), str) and entry[f].strip() for f in AUDIT_FIELDS
        ):
            raise OwnershipError(f"{path}: audit entry for {op} needs non-empty {AUDIT_FIELDS}")
    both = sorted(set(native) & set(audit))
    if both:
        raise OwnershipError(f"{path}: {both} are both native-owned and switched back to Python")
    if len(set(native)) != len(native):
        raise OwnershipError(f"{path}: {OWNERS_KEY!r} lists an operation twice")
    catalog = oc.load_catalog(wire_release or oc.latest_wire_release(wire_root), wire_root)
    unknown = sorted((set(native) | set(audit)) - set(catalog))
    if unknown:
        raise OwnershipError(f"{path}: not in the wire catalog: {unknown}")
    return Ownership(tuple(sorted(native)), {op: dict(audit[op]) for op in sorted(audit)})


def _differed(report: oc.Report) -> bool:
    """The case RAN and its result differed. A case that could not run, or whose cleanup failed,
    is a failure of the check, not drift, and is reported under its own message."""
    return any(not any(m in p for m in UNRUN_MARKERS) for p in report.problems)


def drift_check(
    corpus: Path,
    ownership: Ownership,
    factory: FixtureFactory,
    *,
    jobs: int | None = None,
    allow_minor_mismatch: bool = False,
    work_dir: Path | None = None,
) -> oc.Report:
    """Replay the corpus of every native-owned operation against this tree's Python.

    FAILED, naming each operation whose recorded cases differ, when a Python change has not been
    followed by its port. Operations switched back to Python by audit entry are skipped and named
    on the first line. No native-owned operation means nothing to check, which is the M1 state.
    """
    report = oc.Report()
    for op, entry in ownership.audit.items():
        report.flag(
            f"switched-to-python:{op}",
            f"{op} runs Python by audit entry ({entry['reason']}; {entry['by']})",
        )
    if not ownership.native:
        report.flag(NO_NATIVE_FLAG, "nothing is native-owned; the drift gate replayed 0 cases")
        return report
    run = replay_parallel(
        corpus,
        factory,
        jobs=jobs,
        operations=ownership.native,
        allow_minor_mismatch=allow_minor_mismatch,
        work_dir=work_dir,
    )
    differed = [(op, name) for op, name, r in run.cases if _differed(r)]
    for op in sorted({op for op, _ in differed}):
        failed = [name for o, name in differed if o == op]
        total = sum(1 for o, _n, _r in run.cases if o == op)
        report.problems.append(
            f"DRIFT {op}: Python changed and the port has not followed "
            f"({len(failed)} of {total} cases differ: {', '.join(failed)}); follow it with the "
            f"port or switch {op} back to Python with an audit entry"
        )
    report.problems.extend(run.report.problems)
    for flag_name in run.report.flag_names:
        report.flag(flag_name)
    report.flags.extend(run.report.flags)
    report.checked = run.report.checked
    return report


# --- the CLI's real-bh fixtures ----------------------------------------------------------------


def config_fixture_factory(argv0: Sequence[str], template: Path | None = None) -> FixtureFactory:
    """A factory of private ``bh`` config worlds: own ``BH_HOME``, ``HOME``, ``BH_WORKTREES`` and
    ``BH_CONFIG``, the config copied from ``template/config.yaml`` when given. No bd store or git
    repo: the corpus bead supplies richer factories for those, with ``copy_template``."""
    path = os.environ.get("PATH", "")

    def build(case_dir: Path, operation: str, name: str) -> CaseFixture:
        home, dirs, wts = case_dir / "bh-home", case_dir / "home", case_dir / "worktrees"
        tmp = case_dir / "tmp"  # bh writes fixed-name dirs under TMPDIR; never share the fence's
        for d in (home, dirs, wts, tmp):
            d.mkdir(parents=True)
        cfg = case_dir / "config.yaml"
        source = template / "config.yaml" if template is not None else None
        cfg.write_text(source.read_text() if source is not None and source.exists() else "")
        env = {
            "PATH": path,
            "HOME": str(dirs),
            "TMPDIR": str(tmp),
            "BH_HOME": str(home),
            "BH_CONFIG": str(cfg),
            "BH_WORKTREES": str(wts),
            "BH_SKIP_SETUP_CHECK": "1",
            isolation.FENCE_MARKER[0]: os.environ.get(isolation.FENCE_MARKER[0], ""),
        }
        runner = oc.subprocess_runner(list(argv0), env=env, cwd=case_dir)
        return CaseFixture(runner, {REQUIRED_ROOT: home, "home": dirs, "config": cfg, "tmp": tmp})

    return build


def _default_argv0() -> list[str]:
    return [str(Path(sys.executable).parent / "bh")]


def _replay_argv0(bh: Path | None, bh_env: Sequence[str]) -> list[str] | None:
    """The argv prefix of ``replay --bh``: ``[env, NAME=VALUE..., bh]`` (``None`` without
    ``--bh``). Anything that would make the replay run something else fails (rule 4)."""
    if bh is None:
        if bh_env:
            raise OracleError("--bh-env needs --bh")
        return None
    path = bh.resolve()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise OracleError(f"--bh {bh} is not an executable file")
    pairs = []
    for pair in bh_env:
        name, sep, _value = pair.partition("=")
        if not sep or not name or not name.replace("_", "").isalnum():
            raise OracleError(f"--bh-env {pair!r} is not NAME=VALUE")
        pairs.append(pair)
    if not pairs:
        return [str(path)]
    env = shutil.which("env")
    if env is None:
        raise OracleError("--bh-env needs env(1) on PATH")
    return [env, *pairs, str(path)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("replay", "drift"):
        p = sub.add_parser(name)
        p.add_argument("--corpus", type=Path, required=True)
        p.add_argument("--template", type=Path, default=None)
        p.add_argument("--templates", type=Path, default=None)
        p.add_argument("-j", "--jobs", type=int, default=None)
        if name == "drift":
            p.add_argument("--owners", type=Path, required=True)
        else:
            p.add_argument("--bh", type=Path, default=None, help="replay against this bh")
            p.add_argument("--bh-env", action="append", default=[], metavar="NAME=VALUE")
            p.add_argument("--only", action="append", default=None, metavar="OPERATION")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        argv0 = _default_argv0()
        if args.command == "replay":
            argv0 = _replay_argv0(args.bh, args.bh_env) or argv0
        # Each case is built in the fixture ITS ENTRY names (bh-m53a0u): the template is part of the
        # corpus, so an unplanted case cannot read as drift. ``--template`` is only the fallback
        # for a case that records no fixture.
        from harness import oracle_corpus

        # One recording per bd release (bh-evydg6): the installed bd picks which one replays.
        args.corpus = oracle_corpus.corpus_for_installed_bd(args.corpus)
        templates = args.templates or oracle_corpus.TEMPLATES_ROOT
        cache = oracle_corpus.TemplateCache(templates)
        factory = oracle_corpus.corpus_fixture_factory(
            args.corpus,
            templates,
            argv0,
            fallback_template=args.template,
            cache=cache,
        )
        jobs = default_jobs() if args.jobs is None else args.jobs
        if args.command == "drift":
            ownership = load_ownership(args.owners)
            cache.prewarm(
                sorted(oracle_corpus.recorded_templates(args.corpus, ownership.native)), jobs
            )
            report = drift_check(args.corpus, ownership, factory, jobs=jobs)
            counts: dict[str, int] = {}
        else:
            cache.prewarm(sorted(oracle_corpus.recorded_templates(args.corpus, args.only)), jobs)
            run = replay_parallel(args.corpus, factory, jobs=jobs, operations=args.only)
            report = run.report
            counts = {}
            for operation, _name, _case in run.cases:
                counts[operation] = counts.get(operation, 0) + 1
    except OracleError as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(report.summary())
    # After the verdict: how many cases each operation replayed, so one replay of many operations
    # still proves each one's count (crates/beadhive/tests/native_replay.rs reads these lines).
    for operation in sorted(counts):
        print(f"{REPLAYED_PREFIX}{operation}: {counts[operation]}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
