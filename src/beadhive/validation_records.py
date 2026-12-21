"""Durable validation executions and decisions.

Runs are execution facts; uses are gate decisions.  They deliberately have different
identities so concurrent executions and repeated/reused decisions never overwrite one another.
All state lives below the shared git-private root, never in a verification checkout.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import shutil
import signal
import stat
import statistics
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from . import host, private_paths, state_services
from .modules.state import ValidationQuery, ValidationRecord
from .modules.work.domain import remote_validation as remote_contract
from .modules.work.domain.advisory_verdict import (
    ADVISORY_MAX_JUNIT_BYTES as ADVISORY_MAX_JUNIT_BYTES,  # re-exported (bh-euyxw3 name)
)
from .modules.work.domain.advisory_verdict import (
    AdvisoryInputError,
    cross_check_junit,
    parse_advisory_verdict,
    summarize_junit,
)

Lifecycle = Literal["running", "completed", "abandoned"]
Verdict = Literal["green", "red", "none"]
PROTOCOL_NAME = "beadhive-validation-result"
PROTOCOL_VERSION = 1
PROTOCOL_CONFIG_V1 = f"{PROTOCOL_NAME}/v1"
PROTOCOL_RESULT_ENV = "BH_VALIDATION_RESULT_PATH"
INFRASTRUCTURE_REASONS = frozenset(
    {"missing_binary", "checkout_failure", "setup_failure", "interrupted", "owner_dead"}
)

_VERDICT_LOCKS_GUARD = threading.Lock()
_VERDICT_LOCKS: dict[str, threading.RLock] = {}

#: Parsed run manifests, keyed by path and validated against the file's identity, while a
#: :func:`manifest_cache` scope is open; ``None`` (the default) re-reads every manifest.
_MANIFEST_CACHE: dict[str, tuple[tuple[int, int, int, int, int], dict]] | None = None
_MANIFEST_CACHE_GUARD = threading.Lock()
_MANIFEST_CACHE_DEPTH = 0

#: The release-lane wait of the gate in flight in this process (bh-7yqvzp): set by the gate's
#: admission while a :func:`release_lane_scope` is open, stamped on every run manifest the gate
#: then begins (``release_lane``), and cleared when the scope closes.
_RELEASE_LANE_WAIT: dict | None = None
_RELEASE_LANE_DEPTH = 0
_RELEASE_LANE_GUARD = threading.Lock()


@contextmanager
def release_lane_scope() -> Iterator[None]:
    """One gate's scope for :func:`note_release_lane_wait`: a wait noted inside it is stamped
    on the run manifests begun inside it, and on no other."""
    global _RELEASE_LANE_WAIT, _RELEASE_LANE_DEPTH
    with _RELEASE_LANE_GUARD:
        _RELEASE_LANE_DEPTH += 1
        if _RELEASE_LANE_DEPTH == 1:
            _RELEASE_LANE_WAIT = None
    try:
        yield
    finally:
        with _RELEASE_LANE_GUARD:
            _RELEASE_LANE_DEPTH -= 1
            if _RELEASE_LANE_DEPTH == 0:
                _RELEASE_LANE_WAIT = None


def note_release_lane_wait(record: dict) -> None:
    """Record that this gate's remote dispatch waited for the release lane (``{"release":
    <sha>, "waited_seconds": <s>}``).  Outside a :func:`release_lane_scope` it is not kept."""
    global _RELEASE_LANE_WAIT
    with _RELEASE_LANE_GUARD:
        if _RELEASE_LANE_DEPTH > 0:
            _RELEASE_LANE_WAIT = dict(record)


def _release_lane_wait() -> dict | None:
    with _RELEASE_LANE_GUARD:
        return dict(_RELEASE_LANE_WAIT) if _RELEASE_LANE_WAIT is not None else None


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


#: Reads the 1/5/15-minute load average; ``os.getloadavg`` by default, a planted tuple in tests.
LoadProvider = Callable[[], tuple[float, float, float]]


def load_snapshot(provider: LoadProvider | None = None) -> dict | None:
    """The 1- and 5-minute load average now, or ``None`` where the host cannot report one."""
    try:
        one, five, _fifteen = (provider or os.getloadavg)()
    except (OSError, AttributeError, ValueError):
        return None
    return {"load1": round(float(one), 2), "load5": round(float(five), 2)}


def admission_view(run: dict | None) -> dict:
    """The admission-wait and load facts of a run record; every field is ``None`` when absent.

    Reads records written before these fields existed without error.
    """
    raw = (run or {}).get("admission")
    admission = raw if isinstance(raw, dict) else {}
    wait = admission.get("wait_seconds")
    if wait is None:
        wait = admission.get("queue_seconds")
    return {
        "wait_seconds": wait,
        "command_wait_seconds": admission.get("command_wait_seconds"),
        "load_at_admission": admission.get("load_at_admission"),
        "load_at_completion": admission.get("load_at_completion"),
    }


def _load_text(load: object) -> str:
    if not isinstance(load, dict):
        return "n/a"
    return f"{load.get('load1')}/{load.get('load5')}"


def admission_line(run: dict | None) -> str | None:
    """One summary line of the run's admission wait and host load, or ``None`` with no facts."""
    view = admission_view(run)
    if view["wait_seconds"] is None and view["load_at_admission"] is None:
        return None
    wait = view["wait_seconds"]
    waited = f"{float(wait):.3f}s" if wait is not None else "n/a"
    return (
        f"  admission wait {waited}; load 1m/5m at admission "
        f"{_load_text(view['load_at_admission'])}, at completion "
        f"{_load_text(view['load_at_completion'])}"
    )


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(value, sort_keys=True) + "\n")
    os.replace(tmp, path)


def _thread_verdict_lock(root: Path) -> threading.RLock:
    key = os.path.abspath(root)
    with _VERDICT_LOCKS_GUARD:
        return _VERDICT_LOCKS.setdefault(key, threading.RLock())


@contextmanager
def _verdict_transaction(root: Path | None) -> Iterator[bool]:
    """Serialize manifest publication with reconstruction of the derived verdict index.

    The manifest directory is authoritative, but an atomic pointer replace alone cannot stop a
    rebuild from publishing a stale snapshot over a concurrently completed run.  Every
    production manifest writer and both pointer writers therefore share this validation-root
    transaction lock.  The in-process lock is required in addition to ``flock`` because
    same-process flock semantics vary across supported kernels.

    Lock failure remains best-effort ledger failure: callers withhold the record/pointer and run
    validation normally.  The persistent lock file contains no decision data and is not an
    additional index.
    """
    if root is None:
        yield False
        return
    lock_path = root / ".verdict-transaction.lock"
    thread_lock = _thread_verdict_lock(root)
    with thread_lock:
        try:
            root.mkdir(parents=True, exist_ok=True)
            stream = lock_path.open("a+")
        except OSError:
            yield False
            return
        try:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


def _write_manifest(path: Path, value: dict) -> None:
    """Persist one typed run fact through the state port and verdict transaction."""

    def write(record: ValidationRecord) -> ValidationRecord:
        # <validation>/runs/<run-id>/manifest.json -> <validation>
        try:
            root = path.parents[2]
        except IndexError:
            raise OSError("validation manifest path has no validation root") from None
        with _verdict_transaction(root) as locked:
            if not locked:
                raise OSError("validation verdict transaction lock is unavailable")
            _atomic_json(path, record.to_mapping())
        return record

    state_services.validation_record_service(write=write).write(
        ValidationRecord.from_mapping(value)
    )


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(16)}"


def _validation_root(hive: str | Path, *, create: bool = False) -> Path | None:
    hive = Path(hive)
    root = (
        private_paths.ensure_git_private_root(hive)
        if create
        else private_paths.git_private_root(hive)
    )
    return root / "validation" if root is not None else None


def artifact_root(hive: str | Path, configured: object = None) -> Path | None:
    """Absolute root for relocatable raw validation artifacts.

    Environment wins over config so CI can upload a run directory from a mounted
    volume. Relative values are rejected rather than acquiring accidental cwd
    semantics; the caller treats that as a validation setup error.
    """
    raw = os.environ.get("BH_VALIDATION_ARTIFACT_ROOT") or configured or ""
    if raw:
        root = Path(str(raw)).expanduser()
        if not root.is_absolute():
            raise ValueError("validation artifact root must be absolute")
        return root
    root = private_paths.ensure_repo_private_root(hive)
    return root / "validation" / "runs" if root is not None else None


def artifact_paths(hive: str | Path, run_id: str, configured: object = None) -> dict | None:
    """Allocate one fresh complete artifact directory for a run, or safely miss."""
    root = artifact_root(hive, configured)
    if root is None:
        return None
    directory = root / run_id
    reports = directory / "reports"
    try:
        reports.mkdir(parents=True, exist_ok=False)
    except (FileExistsError, OSError):
        return None
    # The default lives in the primary checkout so artifact retention survives
    # verify-worktree removal; keep that private root out of ordinary git status.
    if not (os.environ.get("BH_VALIDATION_ARTIFACT_ROOT") or configured):
        # Lazy adapter edge: importing observaloop_env pulls the worktree facade, converge,
        # triage_store, and validation_ledger back into this module.  At module import time that
        # forms a cycle before the verdict predicates below exist.  Artifact allocation is the
        # only path that needs the git-exclude adapter, so bind it at the effect boundary.
        from . import observaloop_env

        observaloop_env._git_exclude(Path(hive), ".bh/")
    return {
        "directory": str(directory),
        "reports": str(reports),
        "gate_log": str(directory / "gate.log"),
    }


def begin_run(
    hive: str | Path,
    *,
    bead: str | None,
    phase: str,
    branch: str | None,
    worktree: str | Path | None,
    sha: str,
    tree: str,
    command_hash: str,
    command: str | None = None,
    owner_pid: int | None = None,
    owner_start: str | None = None,
    artifact_root_config: object = None,
    admission: dict | None = None,
    priority: dict | None = None,
    memory: dict | None = None,
    load_provider: LoadProvider | None = None,
) -> dict | None:
    """Allocate an independent running record using mkdir as the atomic claim."""
    root = _validation_root(hive, create=True)
    if root is None:
        return None
    for _ in range(16):
        run_id = _new_id("run")
        directory = root / "runs" / run_id
        try:
            directory.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        except OSError:
            return None
        try:
            artifacts = artifact_paths(hive, run_id, artifact_root_config)
        except ValueError:
            # A relative configured root is explicitly invalid; leave no partial
            # control directory that could be mistaken for a live run.
            try:
                directory.rmdir()
            except OSError:
                pass
            return None
        if artifacts is None:
            try:
                directory.rmdir()
            except OSError:
                pass
            return None
        pid = os.getpid() if owner_pid is None else owner_pid
        manifest = {
            "schema": 1,
            "run_id": run_id,
            "bead": bead,
            "phase": phase,
            "branch": branch,
            "worktree": str(Path(worktree).resolve()) if worktree else None,
            "sha": sha,
            "tree": tree,
            "command_hash": command_hash,
            "command": command,
            "owner": {
                "host": host.host_id(),
                "pid": pid,
                "start_token": owner_start,
            },
            "started_at": _now(),
            "finished_at": None,
            "lifecycle": "running",
            "verdict": "none",
            "exit_code": None,
            "signal": None,
            "reason": None,
            "admission": {
                "slot": admission.get("slot"),
                "queue_seconds": admission.get("queue_seconds"),
                "memory": admission.get("memory"),
                # Admission wait (queue plus any memory-floor wait), time from command start to
                # first admission, and the host load when the run started executing.
                "wait_seconds": admission.get("wait_seconds", admission.get("queue_seconds")),
                "command_wait_seconds": admission.get("command_wait_seconds"),
                "load_at_admission": admission.get("load_at_admission")
                or load_snapshot(load_provider),
                "load_at_completion": None,
            }
            if isinstance(admission, dict)
            else None,
            "priority": dict(priority) if isinstance(priority, dict) else None,
            # Planned memory bounds; peak/oom evidence is attached when the child exits.
            "memory": dict(memory) if isinstance(memory, dict) else None,
            "artifacts": artifacts,
        }
        lane_wait = _release_lane_wait()
        if lane_wait is not None:
            # This gate's remote dispatch waited for the frame's release lane (bh-7yqvzp).
            manifest["release_lane"] = lane_wait
        try:
            _write_manifest(directory / "manifest.json", manifest)
            # Derived, reconstructable pointer.  It contains identity only, never lifecycle truth.
            _atomic_json(root / "active" / f"{run_id}.json", {"schema": 1, "run_id": run_id})
        except OSError:
            return None
        return manifest
    return None


def _read_run_manifest(path: Path | None, expected_run_id: str) -> dict | None:
    """Read one already-resolved manifest while preserving identity validation.

    Directory queries resolve the canonical Git-private root once and call this helper for each
    child.  Keeping path resolution out of this loop avoids two Git subprocesses per manifest;
    requiring the directory's run id here preserves the public reader's fail-closed semantics.
    """
    if path is None or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("run_id") == expected_run_id else None


@contextmanager
def manifest_cache() -> Iterator[None]:
    """Reuse parsed run manifests across directory scans for the duration of the block.

    One selective validation looks up a verdict per key, and each lookup scans every retained
    manifest (12,712 of them on the factory, December 2026: about 1.5 s a scan and 17 scans
    per `bh work check`, bh-ez4hp4). Inside this scope a manifest is parsed once and reused
    while its file identity (device, inode, mtime, ctime, size) is unchanged. Manifests are
    only ever replaced atomically (`_atomic_json`), so a rewrite always presents a new identity
    and is re-read; new run directories are always seen because the listing itself is never
    cached. Scoped rather than global so a long-lived process does not keep every manifest
    resident. Nested scopes share the outermost cache."""
    global _MANIFEST_CACHE, _MANIFEST_CACHE_DEPTH
    with _MANIFEST_CACHE_GUARD:
        _MANIFEST_CACHE_DEPTH += 1
        if _MANIFEST_CACHE is None:
            _MANIFEST_CACHE = {}
    try:
        yield
    finally:
        with _MANIFEST_CACHE_GUARD:
            _MANIFEST_CACHE_DEPTH -= 1
            if _MANIFEST_CACHE_DEPTH == 0:
                _MANIFEST_CACHE = None


def _read_cached_manifest(
    path: str, expected_run_id: str, cache: dict[str, tuple[tuple[int, int, int, int, int], dict]]
) -> dict | None:
    """`_read_run_manifest` through the scope cache; a fresh top-level copy on every call."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    identity = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    hit = cache.get(path)
    if hit is None or hit[0] != identity:
        value = _read_run_manifest(Path(path), expected_run_id)
        if value is None:
            cache.pop(path, None)
            return None
        hit = cache[path] = (identity, value)
    value = hit[1]
    return dict(value) if value.get("run_id") == expected_run_id else None


def _read_run_directory(directory: Path | None) -> list[dict]:
    """Read every authoritative manifest below an already-resolved runs directory."""
    if directory is None or not directory.is_dir():
        return []
    cache = _MANIFEST_CACHE
    if cache is None:
        return [
            value
            for child in sorted(directory.iterdir(), key=lambda path: path.name)
            if child.is_dir()
            and (value := _read_run_manifest(child / "manifest.json", child.name)) is not None
        ]
    return [
        value
        for child in sorted(os.scandir(directory), key=lambda entry: entry.name)
        if child.is_dir()
        and (
            value := _read_cached_manifest(
                os.path.join(child.path, "manifest.json"), child.name, cache
            )
        )
        is not None
    ]


def read_run(hive: str | Path, run_id: str) -> dict | None:
    """Read one run after independently resolving its canonical private root."""
    root = _validation_root(hive)
    path = root / "runs" / run_id / "manifest.json" if root else None
    return _read_run_manifest(path, run_id)


def mark_artifacts_uploaded(hive: str | Path, run_id: str) -> dict | None:
    """Record CI handoff, then retain only the newest raw artifact set per tree."""
    current = read_run(hive, run_id)
    if current is None:
        return None
    current["artifacts_uploaded_at"] = _now()
    root = _validation_root(hive)
    try:
        _write_manifest(root / "runs" / run_id / "manifest.json", current)
    except OSError:
        return None
    prune_artifacts(hive)
    return current


def attach_summary(hive: str | Path, run_id: str, summary: dict) -> dict | None:
    """Attach bounded report metadata to a run without copying raw artifacts."""
    current = read_run(hive, run_id)
    root = _validation_root(hive)
    if current is None or root is None:
        return None
    current["summary"] = summary
    try:
        _write_manifest(root / "runs" / run_id / "manifest.json", current)
    except OSError:
        return None
    return current


def attach_priority(hive: str | Path, run_id: str, priority: dict) -> dict | None:
    """Replace the planned scheduling policy with the policy used at the execution boundary."""
    current = read_run(hive, run_id)
    root = _validation_root(hive)
    if current is None or root is None:
        return None
    current["priority"] = dict(priority)
    try:
        _write_manifest(root / "runs" / run_id / "manifest.json", current)
    except OSError:
        return None
    return current


def attach_memory(hive: str | Path, run_id: str, memory: dict) -> dict | None:
    """Record the memory bounds actually applied and the run's measured peak (bh-jg7fy)."""
    current = read_run(hive, run_id)
    root = _validation_root(hive)
    if current is None or root is None:
        return None
    current["memory"] = dict(memory)
    try:
        _write_manifest(root / "runs" / run_id / "manifest.json", current)
    except OSError:
        return None
    return current


def prune_artifacts(hive: str | Path) -> int:
    """Apply bounded raw-artifact retention without deleting control manifests.

    A running run, a run still referenced by a gate-use, and the newest raw
    directory for a tree with retry/red history are protected.  After an upload
    handoff, superseded raw reports/logs are removable; manifests remain as the
    small durable execution history.
    """
    root = _validation_root(hive)
    runs_dir = root / "runs" if root else None
    if runs_dir is None or not runs_dir.is_dir():
        return 0
    runs = _read_run_directory(runs_dir)
    # Uses are an audit trail, not a raw-artifact retention lease: every ordinary
    # completed execution creates one, so treating them as permanent references
    # makes cleanup a no-op. The bounded verdict index is the actual live decision
    # index and (when it names a run) is the only decision reference that protects
    # raw artifacts after CI has acknowledged upload.
    referenced = _verdict_run_ids(root)
    if referenced is None:
        return 0
    by_tree: dict[str, list[dict]] = {}
    for run in runs:
        by_tree.setdefault(str(run.get("tree") or ""), []).append(run)
    keep: set[str] = set(referenced)
    for group in by_tree.values():
        group.sort(key=_run_order_key)
        if any(r.get("lifecycle") == "running" for r in group):
            keep.update(r["run_id"] for r in group if r.get("lifecycle") == "running")
        # Red or repeated same-tree history earns the newest uploadable raw set.
        if len(group) > 1 or any(r.get("verdict") == "red" for r in group):
            keep.add(group[-1]["run_id"])
    removed = 0
    for run in runs:
        artifacts = run.get("artifacts") or {}
        raw_directory = artifacts.get("directory")
        directory = (
            Path(raw_directory) if isinstance(raw_directory, str) and raw_directory else None
        )
        if (
            run["run_id"] not in keep
            and run.get("lifecycle") != "running"
            and run.get("artifacts_uploaded_at")
            and directory is not None
            and directory.is_dir()
        ):
            run["artifacts"] = {"pruned_at": _now()}
            try:
                _write_manifest(runs_dir / run["run_id"] / "manifest.json", run)
            except OSError:
                continue
            shutil.rmtree(directory, ignore_errors=True)
            removed += 1
    return removed


def _verdict_run_ids(root: Path) -> set[str] | None:
    """Read canonical verdict pointers; malformed pointers fail retention closed."""
    verdicts = root / "verdicts"
    if not verdicts.is_dir():
        return set()
    referenced: set[str] = set()
    for path in verdicts.rglob("*.json"):
        try:
            value = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        run_id = value.get("run_id") if isinstance(value, dict) else None
        if not isinstance(run_id, str) or not run_id:
            return None
        referenced.add(run_id)
    return referenced


def finish_run(
    hive: str | Path,
    run_id: str,
    *,
    exit_code: int | None = None,
    signal_number: int | None = None,
    reason: str | None = None,
    protocol: dict | None = None,
    load_provider: LoadProvider | None = None,
) -> dict | None:
    """Atomically transition running to completed with a fail-closed typed verdict.

    Infrastructure/setup failures and interruptions have verdict ``none``.  An ordinary
    command is green only at exit zero and red otherwise.  A protocol may refine a nonzero
    result only when it is the exact trusted v1 schema; malformed or contradictory output is
    ignored and therefore cannot downgrade red.
    """
    current = read_run(hive, run_id)
    if current is None or current.get("lifecycle") != "running":
        return None
    verdict: Verdict
    if (
        signal_number is not None
        or exit_code is None
        or reason in {"missing_binary", "checkout_failure", "setup_failure", "interrupted"}
    ):
        verdict = "none"
    else:
        verdict = "green" if exit_code == 0 else "red"
    typed = parse_protocol(protocol, exit_code=exit_code)
    if typed is not None:
        verdict = typed["verdict"]
        reason = typed.get("reason") or reason
    current.update(
        lifecycle="completed",
        verdict=verdict,
        exit_code=exit_code,
        signal=signal_number,
        reason=reason,
        finished_at=_now(),
    )
    if isinstance(current.get("admission"), dict):
        current["admission"]["load_at_completion"] = load_snapshot(load_provider)
    root = _validation_root(hive)
    if root is None:
        return None
    try:
        _write_manifest(root / "runs" / run_id / "manifest.json", current)
        (root / "active" / f"{run_id}.json").unlink(missing_ok=True)
    except OSError:
        return None
    return current


def parse_protocol(value: object, *, exit_code: int | None) -> dict | None:
    """Validate the explicitly versioned runner-result protocol.

    Schema: ``{"protocol":"beadhive-validation-result","version":1,
    "verdict":"green|red|none","reason":string|null}``.  Green is contradictory with a
    nonzero/missing exit and is rejected.  Unknown keys are rejected to keep v1 unambiguous.
    """
    if not isinstance(value, dict) or set(value) - {"protocol", "version", "verdict", "reason"}:
        return None
    if value.get("protocol") != PROTOCOL_NAME or value.get("version") != PROTOCOL_VERSION:
        return None
    verdict = value.get("verdict")
    reason = value.get("reason")
    if (
        verdict not in {"green", "red", "none"}
        or reason is not None
        and not isinstance(reason, str)
    ):
        return None
    if verdict == "green" and exit_code != 0:
        return None
    return {"verdict": verdict, "reason": reason}


def protocol_path(drop: Path, configured: object) -> Path | None:
    """Return the v1 drop path only for the exact explicit config value."""
    return Path(drop) / "validation-result.json" if configured == PROTOCOL_CONFIG_V1 else None


def read_protocol(path: Path | None) -> dict | None:
    """Read a regular JSON protocol drop; special/malformed/missing files are absent."""
    if path is None or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def abandon_run(hive: str | Path, run_id: str, *, reason: str = "owner_dead") -> dict | None:
    current = read_run(hive, run_id)
    if current is None or current.get("lifecycle") != "running":
        return None
    current.update(lifecycle="abandoned", verdict="none", reason=reason, finished_at=_now())
    root = _validation_root(hive)
    if root is None:
        return None
    try:
        _write_manifest(root / "runs" / run_id / "manifest.json", current)
        (root / "active" / f"{run_id}.json").unlink(missing_ok=True)
    except OSError:
        return None
    return current


def record_use(
    hive: str | Path,
    *,
    run_id: str,
    bead: str | None,
    phase: str,
    branch: str | None,
    worktree: str | Path | None,
    sha: str,
    tree: str,
    command_hash: str,
    reused: bool,
    coalesced: bool = False,
) -> dict | None:
    """Record one gate decision; reuse points at the original run without creating a run."""
    root = _validation_root(hive, create=True)
    if root is None or _read_run_manifest(root / "runs" / run_id / "manifest.json", run_id) is None:
        return None
    for _ in range(16):
        use_id = _new_id("use")
        path = root / "uses" / f"{use_id}.json"
        if path.exists():
            continue
        value = {
            "schema": 1,
            "use_id": use_id,
            "run_id": run_id,
            "reused": bool(reused),
            "coalesced": bool(coalesced),
            "bead": bead,
            "phase": phase,
            "branch": branch,
            "worktree": str(Path(worktree).resolve()) if worktree else None,
            "sha": sha,
            "tree": tree,
            "command_hash": command_hash,
            "created_at": _now(),
        }
        try:
            # Exclusive create prevents the vanishingly unlikely id collision from overwriting.
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x") as stream:
                json.dump(value, stream, sort_keys=True)
                stream.write("\n")
        except FileExistsError:
            continue
        except OSError:
            return None
        return value
    return None


def record_bypass(hive: str | Path, value: dict) -> dict | None:
    """Persist one validation bypass decision without creating a run or verdict pointer.

    Bypasses are gate decisions, not executions.  Their own directory makes that distinction
    structural: readers looking for reusable runs never see these records, while operators retain
    a durable audit trail even though no command or checkout was started.
    """
    root = _validation_root(hive, create=True)
    if root is None:
        return None
    for _ in range(16):
        bypass_id = _new_id("bypass")
        path = root / "bypasses" / f"{bypass_id}.json"
        record = {
            "schema": 1,
            "bypass_id": bypass_id,
            "status": "BYPASSED",
            **value,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x") as stream:
                json.dump(record, stream, sort_keys=True)
                stream.write("\n")
        except FileExistsError:
            continue
        except OSError:
            return None
        return record
    return None


def signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except (ValueError, TypeError):
        return str(number)


def is_completed_verdict(value: object) -> bool:
    """Whether ``value`` is a structurally authentic completed execution verdict.

    JSON booleans are integers in Python, so exact ``type(...) is int`` checks are deliberate:
    ``schema: true`` and ``exit_code: false`` are malformed records, never v1/exit-zero facts.
    """
    if not isinstance(value, dict):
        return False
    exit_code = value.get("exit_code")
    signal_number = value.get("signal")
    reason = value.get("reason")
    return (
        type(value.get("schema")) is int
        and value.get("schema") == 1
        and isinstance(value.get("run_id"), str)
        and bool(value.get("run_id"))
        and value.get("lifecycle") == "completed"
        and value.get("verdict") in {"green", "red", "none"}
        and (exit_code is None or type(exit_code) is int)
        and (signal_number is None or type(signal_number) is int)
        and (reason is None or isinstance(reason, str))
    )


def is_qualifying_green(value: object) -> bool:
    """The one exact predicate that may authorize validation reuse."""
    if not is_completed_verdict(value):
        return False
    assert isinstance(value, dict)  # narrowed by is_completed_verdict
    return (
        value.get("verdict") == "green"
        and type(value.get("exit_code")) is int
        and value.get("exit_code") == 0
        and value.get("signal") is None
        and value.get("reason") not in INFRASTRUCTURE_REASONS
    )


def completed_run(hive: str | Path, *, tree: str, command_hash: str) -> dict | None:
    """Newest completed run for an exact tree/command identity, or ``None``."""
    root = _validation_root(hive)
    directory = root / "runs" if root else None
    if directory is None or not directory.is_dir():
        return None
    matches = [
        value
        for value in _read_run_directory(directory)
        if value.get("lifecycle") == "completed"
        and value.get("tree") == tree
        and value.get("command_hash") == command_hash
    ]
    return max(matches, key=_run_order_key, default=None)


def matching_runs(hive: str | Path, *, tree: str, command_hash: str) -> list[dict]:
    """Every readable manifest for one exact verdict identity.

    The verdict index is derived state, so reconstruction must see red, none, and abandoned
    executions too: a later non-green execution revokes an earlier green pointer.
    """
    root = _validation_root(hive)
    directory = root / "runs" if root else None
    if directory is None or not directory.is_dir():
        return []
    return [
        value
        for value in _read_run_directory(directory)
        if value.get("tree") == tree and value.get("command_hash") == command_hash
    ]


def latest_run(hive: str | Path, *, tree: str, command_hash: str) -> dict | None:
    """Newest execution fact for an exact identity, regardless of lifecycle/verdict."""
    query = ValidationQuery(tree, command_hash)

    def latest(selected: ValidationQuery) -> ValidationRecord | None:
        value = max(
            matching_runs(hive, tree=selected.tree, command_hash=selected.command_hash),
            key=_run_order_key,
            default=None,
        )
        return ValidationRecord.from_mapping(value) if value is not None else None

    record = state_services.validation_record_service(latest=latest).latest(query)
    return record.to_mapping() if record is not None else None


def green_trees(hive: str | Path, *, command_hash: str) -> list[str]:
    """Trees with a qualifying green execution of one command, newest execution first.

    A discovery hint for high-water carry roots, never evidence: each tree is distinct and the
    caller must still re-read it through the verdict path, which applies TTL, the
    newest-execution-wins rule (a later red revokes) and the derived pointer check.
    """
    root = _validation_root(hive)
    directory = root / "runs" if root else None
    if directory is None or not directory.is_dir():
        return []
    greens = sorted(
        (
            value
            for value in _read_run_directory(directory)
            if value.get("command_hash") == command_hash
            and isinstance(value.get("tree"), str)
            and is_qualifying_green(value)
        ),
        key=_run_order_key,
        reverse=True,
    )
    return list(dict.fromkeys(value["tree"] for value in greens))


def _wall_seconds(run: dict) -> float | None:
    try:
        seconds = (
            dt.datetime.fromisoformat(str(run["finished_at"]))
            - dt.datetime.fromisoformat(str(run["started_at"]))
        ).total_seconds()
    except (KeyError, TypeError, ValueError):  # absent, malformed, or naive-vs-aware
        return None
    return seconds if seconds >= 0 else None


def command_durations(
    hive: str | Path, command_hashes: Iterable[str], *, sample: int = 20
) -> dict[str, float]:
    """Median wall seconds of each command's newest completed executions.

    Only real executions count: infrastructure failures and imported legacy history describe
    neither the command's cost nor its tree. A command with no such run is absent from the
    answer, so callers can tell "never measured" from "cheap". This is a scheduling hint, never
    evidence.
    """
    wanted = set(command_hashes)
    root = _validation_root(hive)
    directory = root / "runs" if root else None
    if not wanted or directory is None or not directory.is_dir():
        return {}
    by_command: dict[str, list[dict]] = {}
    for value in _read_run_directory(directory):
        if (
            value.get("command_hash") in wanted
            and value.get("lifecycle") == "completed"
            and value.get("reason") not in INFRASTRUCTURE_REASONS
            and _run_order_key(value)[0] == 1
        ):
            by_command.setdefault(str(value["command_hash"]), []).append(value)
    durations: dict[str, float] = {}
    for command_hash, runs in by_command.items():
        newest = sorted(runs, key=_run_order_key, reverse=True)[: max(1, sample)]
        seconds = [s for s in map(_wall_seconds, newest) if s is not None]
        if seconds:
            durations[command_hash] = statistics.median(seconds)
    return durations


def running_runs(
    hive: str | Path, *, bead: str | None = None, tree: str | None = None
) -> list[dict]:
    """Readable active executions, optionally narrowed to one submit subject."""
    root = _validation_root(hive)
    directory = root / "runs" if root else None
    if directory is None or not directory.is_dir():
        return []
    result = []
    for value in _read_run_directory(directory):
        if value.get("lifecycle") != "running":
            continue
        if bead is not None and value.get("bead") != bead:
            continue
        if tree is not None and value.get("tree") != tree:
            continue
        result.append(value)
    return sorted(result, key=_run_order_key)


def _run_order_key(item: dict) -> tuple[int, str, str]:
    """Stable authority-aware execution ordering, including deterministic ties.

    Imported compatibility history is retained and orders normally against other imported
    history, but it can never outrank an actual canonical execution for the same identity.  This
    second fence complements import-time clock normalization and also repairs stores migrated by
    an older build that retained a future source timestamp.
    """
    provenance = item.get("provenance")
    legacy = (
        isinstance(provenance, dict)
        and provenance.get("kind") == "legacy_import"
        or item.get("phase") in {"legacy-ledger-import", "legacy-triage-import"}
    )
    return (
        0 if legacy else 1,
        str(item.get("finished_at") or item.get("started_at") or ""),
        str(item.get("run_id") or ""),
    )


def migrate_legacy_active(hive: str | Path) -> int:
    """Import 0.15.1 worktree-keyed markers as derived pointers only.

    A marker is linked only when its embedded ``run_id`` names a running manifest with matching
    ownership.  Otherwise it is ignored: active pointers can never manufacture or contradict
    authoritative lifecycle state.
    """
    root = _validation_root(hive, create=True)
    if root is None:
        return 0
    active = root / "active"
    if not active.is_dir():
        return 0
    migrated = 0
    for path in list(active.iterdir()):
        if not path.is_file():
            continue
        try:
            value = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        run_id = value.get("run_id") if isinstance(value, dict) else None
        if not isinstance(run_id, str) or path.name == f"{run_id}.json":
            continue
        manifest = read_run(hive, run_id)
        if manifest is None or manifest.get("lifecycle") != "running":
            continue
        owner = manifest.get("owner", {})
        if any(
            value.get(k) != owner.get(target)
            for k, target in (("host", "host"), ("pid", "pid"), ("pid_start", "start_token"))
        ):
            continue
        try:
            _atomic_json(active / f"{run_id}.json", {"schema": 1, "run_id": run_id})
            path.unlink()
        except OSError:
            continue
        migrated += 1
    return migrated


# ---- advisory remote-run records (bh-euyxw3) -------------------------------------------------
#
# A remote backend (bh-on1qt7: GitHub Actions) runs attest keys on a pushed tree and returns, per
# key and shard, a JUnit report plus a small verdict JSON.  Those results are ADVISORY: they are
# stored under ``<git-private>/validation/advisory/<tree>/`` and nowhere else, carry
# ``kind: advisory``, and have no ``run_id`` / ``lifecycle`` / ``verdict`` fields, so every gate
# reader -- the ``runs/`` manifests, the ``verdicts/`` and ``carried/`` pointers that
# ``validation_ledger.key_verdict`` and ``green_verdict`` read, and ``is_qualifying_green`` --
# can neither find nor accept one.  Only :func:`advisory_records` reads them, for warning lines.
#
# Verdict JSON, schema 1 (unknown fields are rejected; the schema number is bumped on change).
# Its field set, name/id/URL patterns and shard bound live in the remote-validation wire contract
# ``modules.work.domain.remote_validation`` (bh-ggzzgt.3), which also renders the published JSON
# Schema ``docs/schemas/advisory-verdict-v1.schema.json`` from them; ``junit`` and ``counts``
# were added there, ``sha`` made required and ``run_attempt`` added, before schema 1 was first
# released:
#
#   {
#     "schema": 1,                          required, exactly the integer 1
#     "tree": "<40 or 64 hex>",             required, the exact git tree the run validated
#     "sha": "<40 or 64 hex>",              required, the commit the job checked out (both as
#                                           measured: the candidate C's, never the wrapper W's)
#     "key": "stateful",                    required, attest key name ([A-Za-z0-9][A-Za-z0-9._-]*)
#     "shard": {"index": 1, "count": 4},    optional, 1-based, count <= 32; default 1 of 1
#     "backend": "gh-actions",              required, the remote backend TYPE
#     "run_url": "https://...",             required, the run's canonical URL (run_url():
#                                           .../actions/runs/<id>, never attempt-qualified)
#     "run_attempt": 1,                     optional, integer >= 1, the attempt that wrote it
#     "job_url": "https://..." | null,      optional, https URL of the job
#     "wall_seconds": 812.4,                required, number >= 0, measured by the runner
#     "outcome": "pass" | "fail" | "error", required, the runner's view; "error" = infrastructure,
#                                           or a measured checkout that is not the request's
#     "exit_code": 0 | null,                required, the key command's exit code (null: "error")
#     "junit_expected": true,               optional, default true; false for keys with no pytest
#     "bead": "bh-xxxx",                    optional, the bead whose submit pushed the tree
#     "junit": ["pytest-1-x.xml"],          optional, the JUnit file names in junit-<label>;
#                                           every name must be among the supplied reports
#     "counts": {"passed": 2, "failed": 0,  optional, the runner's JUnit tally; must equal
#                "skipped": 1, "errors": 0} the supplied reports' summary, or ingest refuses
#   }
#
# ``junit`` and ``counts`` are absent when ``junit_expected`` is false.
#
# The recorded ``outcome`` folds the JUnit report(s) in and fails closed: "error" when the runner
# says so; "fail" on a "fail" outcome, a nonzero exit code, or any failed/errored case; "vacuous"
# when JUnit was expected but no case ran or every case skipped; "pass" only otherwise.  Malformed
# input raises :class:`AdvisoryInputError` and records nothing.

ADVISORY_KIND = "advisory"
ADVISORY_SCHEMA_VERSION = remote_contract.VERDICT_SCHEMA_VERSION
ADVISORY_DIR = "advisory"
ADVISORY_OUTCOMES = ("pass", "fail", "error", "vacuous")
_advisory_object_id = remote_contract.is_object_id
_advisory_name = remote_contract.is_name


def advisory_outcome(verdict: dict, junit: dict) -> str:
    """The fail-closed recorded outcome of one parsed verdict plus its JUnit summary."""
    if verdict["reported_outcome"] == "error":
        return "error"
    if (
        verdict["reported_outcome"] == "fail"
        or verdict["exit_code"] != 0
        or junit["failed"]
        or junit["errors"]
    ):
        return "fail"
    if verdict["junit_expected"] and (junit["tests"] == 0 or junit["skipped"] == junit["tests"]):
        return "vacuous"
    return "pass"


def build_advisory_record(
    verdict: object,
    junit_paths: Iterable[str | Path],
    *,
    now: Callable[[], str] | None = None,
    backend_name: str | None = None,
) -> dict:
    """One advisory record from a verdict JSON object and that key/shard's JUnit report(s).

    ``backend_name`` (bh-fax3mh) is the NAME of the routing entry whose run produced the verdict
    (routing ADR D1); the record's ``backend`` stays the verdict's, the backend TYPE.  It is
    stored as ``backend_name`` only when given, so a record written without it (every record
    before this field) reads exactly as before.
    """
    if backend_name is not None and not _advisory_name(backend_name):
        raise AdvisoryInputError("advisory backend_name must be a non-empty name")
    parsed = parse_advisory_verdict(verdict)
    paths = [Path(path) for path in junit_paths]
    junit = summarize_junit(paths)
    cross_check_junit(parsed, paths, junit)
    # The runner's own tally is only a cross-check: the record keeps the JUnit summary.
    fields = {name: field for name, field in parsed.items() if name != "counts"}
    named = {} if backend_name is None else {"backend_name": backend_name}
    return {
        "kind": ADVISORY_KIND,
        "schema": ADVISORY_SCHEMA_VERSION,
        **fields,
        **named,
        "junit": junit,
        "outcome": advisory_outcome(parsed, junit),
        "recorded_at": (now or _now)(),
    }


def _advisory_dir(hive: str | Path, *, create: bool = False) -> Path | None:
    root = _validation_root(hive, create=create)
    return root / ADVISORY_DIR if root is not None else None


#: Where ``bh work submit`` records the advisory run it started, one ``<bead>.json`` per bead
#: (bh-8uqmq8; ``modules.work.application.advisory_lane``).  A sibling of ``advisory/``, so the
#: record readers above never see these files.
ADVISORY_RUNS_DIR = "advisory-runs"


def advisory_runs_dir(hive: str | Path, *, create: bool = False) -> Path | None:
    """``<git-private>/validation/advisory-runs`` for ``hive``, or ``None`` without a root."""
    root = _validation_root(hive, create=create)
    return root / ADVISORY_RUNS_DIR if root is not None else None


def _advisory_file(record: dict) -> str:
    shard = record["shard"]
    return f"{record['key']}.shard-{shard['index']}-of-{shard['count']}.json"


def ingest_advisory(
    hive: str | Path,
    verdict: object,
    junit_paths: Iterable[str | Path],
    *,
    now: Callable[[], str] | None = None,
    backend_name: str | None = None,
) -> dict:
    """Validate, fold, and store one advisory record; return it.

    ``verdict`` is the parsed verdict JSON object, or a path to the JSON file.  The record is
    written to ``validation/advisory/<tree>/<key>.shard-<i>-of-<n>.json``; a re-ingest of the
    same tree/key/shard replaces it, and the records of the same tree and key under a different
    shard count (an earlier run split differently) are removed, so they stop warning.  Raises
    :class:`AdvisoryInputError` on malformed input and ``OSError`` when the hive has no
    git-private root -- in neither case is anything written.
    """
    if isinstance(verdict, str | Path):
        try:
            verdict = json.loads(Path(verdict).read_text())
        except (OSError, ValueError) as exc:
            raise AdvisoryInputError(f"cannot read advisory verdict JSON: {exc}") from None
    record = build_advisory_record(verdict, junit_paths, now=now, backend_name=backend_name)
    directory = _advisory_dir(hive, create=True)
    if directory is None:
        raise OSError(f"no git-private root for {hive}; advisory record not stored")
    folder = directory / record["tree"]
    _atomic_json(folder / _advisory_file(record), record)
    _drop_other_shard_counts(folder, record["key"], record["shard"]["count"])
    return record


def _drop_other_shard_counts(folder: Path, key: str, count: int) -> None:
    """Remove ``key``'s records in ``folder`` split into other than ``count`` shards.

    The newest split wins as soon as its FIRST shard is ingested: a partial newer split (some
    shards not ingested yet, or never uploaded) therefore hides an older split's red shard for
    this tree and key.  That is by design -- the older split is stale -- but it means the stored
    records alone never prove a key green: the caller must apply the request's
    ``remote_backend.missing_shards`` and treat any missing shard as not validated.
    """
    for path in folder.glob("*.json"):
        match = _ADVISORY_FILE.fullmatch(path.name)
        if match is None or match["key"] != key or int(match["count"]) == count:
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            continue


#: ``<key>.shard-<i>-of-<n>.json``; the key is everything before the LAST ``.shard-``.
_ADVISORY_FILE = re.compile(r"(?P<key>.+)\.shard-(?P<index>[0-9]+)-of-(?P<count>[0-9]+)\.json")


def is_advisory_record(value: object) -> bool:
    """Whether ``value`` is a structurally valid stored advisory record."""
    if not isinstance(value, dict) or value.get("kind") != ADVISORY_KIND:
        return False
    if type(value.get("schema")) is not int or value.get("schema") != ADVISORY_SCHEMA_VERSION:
        return False
    shard = value.get("shard")
    return (
        _advisory_object_id(value.get("tree"))
        and _advisory_name(value.get("key"))
        and isinstance(shard, dict)
        and type(shard.get("index")) is int
        and type(shard.get("count")) is int
        and isinstance(value.get("run_url"), str)
        and isinstance(value.get("junit"), dict)
        and value.get("outcome") in ADVISORY_OUTCOMES
        and ("backend_name" not in value or _advisory_name(value["backend_name"]))
    )


def advisory_records(
    hive: str | Path, *, tree: str | None = None, bead: str | None = None
) -> list[dict]:
    """Stored advisory records for ``tree``, for ``bead``, or (both given) for either.

    With neither given, every stored record.  Unreadable or malformed files are skipped: these
    records only ever feed warning lines.  Sorted by key, shard, then tree.
    """
    directory = _advisory_dir(hive)
    if directory is None or not directory.is_dir():
        return []
    if tree is not None and bead is None:
        if not _advisory_object_id(tree):
            return []
        trees = [directory / tree]
    else:
        trees = sorted(path for path in directory.iterdir() if path.is_dir())
    found = []
    for folder in trees:
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                value = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if not is_advisory_record(value) or value["tree"] != folder.name:
                continue
            if (
                (tree is None and bead is None)
                or value["tree"] == tree
                or (bead is not None and value.get("bead") == bead)
            ):
                found.append(value)
    return sorted(
        found,
        key=lambda item: (
            item["key"],
            item["shard"]["index"],
            item["shard"]["count"],
            item["tree"],
        ),
    )


def advisory_line(record: dict) -> str:
    """One human line for one advisory record: key, shard, outcome, JUnit counts, run URL."""
    shard = record["shard"]
    where = f" shard {shard['index']}/{shard['count']}" if shard["count"] > 1 else ""
    junit = record["junit"]
    counts = (
        f"{junit.get('failed', 0)} failed, {junit.get('errors', 0)} errors, "
        f"{junit.get('skipped', 0)} skipped of {junit.get('tests', 0)}"
    )
    outcome = str(record["outcome"]).upper()
    return f"advisory {record['key']}{where}: {outcome} ({counts}) — {record['run_url']}"


def advisory_warning_lines(records: Iterable[dict]) -> list[str]:
    """Warning lines for every advisory record that is not a pass; empty when all passed.

    Advisory runs never satisfy or refuse a gate, so callers print these and carry on.
    """
    return [
        f"⚠ {advisory_line(record)} (advisory only; gates ignore remote runs)"
        for record in records
        if record.get("outcome") != "pass"
    ]
