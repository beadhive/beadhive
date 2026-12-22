"""Durable validation executions and decisions.

Runs are execution facts; uses are gate decisions.  They deliberately have different
identities so concurrent executions and repeated/reused decisions never overwrite one another.
All state lives below the shared git-private root, never in a verification checkout.

The records themselves sit behind the run-record store port
(``modules.work.contracts.run_store.RunRecordStore``); :func:`run_store` is where a hive's store
is composed (today the filesystem adapter, ``modules.work.adapters.run_store_fs``). This module
keeps the lifecycle policy -- what a run, a verdict and a use mean -- and reaches the store only
through the port.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import signal
import statistics
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from . import host, private_paths, state_services
from .config_consumer_ports import work_settings as config
from .modules.state import ValidationQuery, ValidationRecord
from .modules.work.adapters import run_store_fs, run_store_index
from .modules.work.adapters.run_store_fs import manifest_cache as manifest_cache
from .modules.work.contracts.run_store import RunQuery, RunRecordStore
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
from .modules.work.domain.run_records import run_order_key

Lifecycle = Literal["running", "completed", "abandoned"]
Verdict = Literal["green", "red", "none"]
PROTOCOL_NAME = "beadhive-validation-result"
PROTOCOL_VERSION = 1
PROTOCOL_CONFIG_V1 = f"{PROTOCOL_NAME}/v1"
PROTOCOL_RESULT_ENV = "BH_VALIDATION_RESULT_PATH"
INFRASTRUCTURE_REASONS = frozenset(
    {"missing_binary", "checkout_failure", "setup_failure", "interrupted", "owner_dead"}
)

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


#: Atomic sorted-JSON replace; the store's own primitive, also used for this module's advisory
#: records and the triage store's results file.
_atomic_json = run_store_fs.atomic_json


def _validation_root(hive: str | Path, *, create: bool = False) -> Path | None:
    hive = Path(hive)
    root = (
        private_paths.ensure_git_private_root(hive)
        if create
        else private_paths.git_private_root(hive)
    )
    return root / "validation" if root is not None else None


def run_store_adapter() -> str:
    """This host's run-record store adapter: ``work.validation_run_store`` from the HOST config
    document (``filesystem``, the default, or ``sqlite``; bh-p65vt6)."""
    return config.validation_run_store()


def run_store_at(validation_root: Path, *, adapter: str | None = None) -> RunRecordStore:
    """The run-record store for an already-resolved ``validation`` root.

    The one adapter-selection point: every reader and writer of validation runs obtains its
    store here or through :func:`run_store`. ``adapter`` (default: :func:`run_store_adapter`)
    picks the filesystem store or, for ``sqlite``, the filesystem store wrapped by its verified
    SQLite index (``modules.work.adapters.run_store_index``); manifests are the same either way.
    """
    store = run_store_fs.FilesystemRunStore(validation_root)
    if (adapter or run_store_adapter()) == "sqlite":
        return run_store_index.SqliteIndexRunStore(store, validation_root=validation_root)
    return store


def rebuild_run_index(hive: str | Path) -> int | None:
    """Recreate the hive's run index from its manifests (read only); runs indexed, or ``None``
    when the hive's private root cannot be resolved. Works whichever adapter is configured."""
    root = _validation_root(hive)
    if root is None:
        return None
    store = run_store_at(root, adapter="sqlite")
    assert isinstance(store, run_store_index.SqliteIndexRunStore)
    return store.rebuild()


def run_index_drift(
    hive: str | Path,
    *,
    limit: int = 64,
    pick=run_store_index.stride_sample,
    adapter: str | None = None,
) -> run_store_index.DriftSample | None:
    """Bounded read-only drift check of the hive's run index (``bh doctor``); ``None`` (nothing
    to check) when the host uses the filesystem adapter, the private root cannot be resolved, or
    no index exists. Never creates the index and never writes a manifest."""
    if (adapter or run_store_adapter()) != "sqlite":
        return None
    root = _validation_root(hive)
    if root is None:
        return None
    store = run_store_at(root, adapter="sqlite")
    assert isinstance(store, run_store_index.SqliteIndexRunStore)
    return store.sample_drift(limit=limit, pick=pick)


#: The command ``bh doctor`` names to rebuild a drifted index (read only over the manifests).
REBUILD_COMMAND = "uv run python -m beadhive.validation_records rebuild-index {hive}"


def main(argv: list[str] | None = None) -> int:
    """``python -m beadhive.validation_records rebuild-index <hive-path>``."""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] != "rebuild-index":
        print("usage: python -m beadhive.validation_records rebuild-index <hive-path>")
        return 2
    count = rebuild_run_index(args[1])
    if count is None:
        print(f"cannot resolve the private root of {args[1]}")
        return 1
    print(f"rebuilt the run index: {count} runs indexed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def run_store(hive: str | Path, *, create: bool = False) -> RunRecordStore | None:
    """The hive's run-record store, or ``None`` when its private root cannot be resolved."""
    root = _validation_root(hive, create=create)
    return run_store_at(root) if root is not None else None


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
    return run_store_fs.artifact_runs_dir(root) if root is not None else None


def artifact_paths(hive: str | Path, run_id: str, configured: object = None) -> dict | None:
    """Allocate one fresh complete artifact directory for a run, or safely miss."""
    root = artifact_root(hive, configured)
    if root is None:
        return None
    allocated = run_store_fs.allocate_artifacts(root, run_id)
    if allocated is None:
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
    return allocated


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
    """Allocate an independent running record using the store's atomic claim."""
    store = run_store(hive, create=True)
    if store is None:
        return None
    for _ in range(16):
        run_id = run_store_fs.new_id("run")
        claimed = store.claim_run(run_id)
        if claimed is False:
            continue
        if claimed is None:
            return None
        try:
            artifacts = artifact_paths(hive, run_id, artifact_root_config)
        except ValueError:
            # A relative configured root is explicitly invalid; leave no partial
            # control directory that could be mistaken for a live run.
            store.release_run(run_id)
            return None
        if artifacts is None:
            store.release_run(run_id)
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
            store.write_manifest(manifest)
            store.mark_active(run_id)
        except OSError:
            return None
        return manifest
    return None


def read_run(hive: str | Path, run_id: str) -> dict | None:
    """Read one run after independently resolving its canonical private root."""
    store = run_store(hive)
    return store.read_run(run_id) if store is not None else None


def _rewrite(hive: str | Path, run_id: str, change: Callable[[dict], None]) -> dict | None:
    """Re-read one run, apply ``change`` and publish the whole manifest again."""
    store = run_store(hive)
    current = store.read_run(run_id) if store is not None else None
    if store is None or current is None:
        return None
    change(current)
    try:
        store.write_manifest(current)
    except OSError:
        return None
    return current


def mark_artifacts_uploaded(hive: str | Path, run_id: str) -> dict | None:
    """Record CI handoff, then retain only the newest raw artifact set per tree."""
    current = _rewrite(hive, run_id, lambda run: run.update(artifacts_uploaded_at=_now()))
    if current is None:
        return None
    prune_artifacts(hive)
    return current


def attach_summary(hive: str | Path, run_id: str, summary: dict) -> dict | None:
    """Attach bounded report metadata to a run without copying raw artifacts."""
    return _rewrite(hive, run_id, lambda run: run.update(summary=summary))


def attach_priority(hive: str | Path, run_id: str, priority: dict) -> dict | None:
    """Replace the planned scheduling policy with the policy used at the execution boundary."""
    return _rewrite(hive, run_id, lambda run: run.update(priority=dict(priority)))


def attach_memory(hive: str | Path, run_id: str, memory: dict) -> dict | None:
    """Record the memory bounds actually applied and the run's measured peak (bh-jg7fy)."""
    return _rewrite(hive, run_id, lambda run: run.update(memory=dict(memory)))


def prune_artifacts(hive: str | Path) -> int:
    """Apply bounded raw-artifact retention without deleting control manifests.

    A running run, a run still referenced by a gate-use, and the newest raw
    directory for a tree with retry/red history are protected.  After an upload
    handoff, superseded raw reports/logs are removable; manifests remain as the
    small durable execution history.
    """
    store = run_store(hive)
    if store is None:
        return 0
    runs = store.runs()
    if not runs:
        return 0
    # Uses are an audit trail, not a raw-artifact retention lease: every ordinary
    # completed execution creates one, so treating them as permanent references
    # makes cleanup a no-op. The bounded verdict index is the actual live decision
    # index and (when it names a run) is the only decision reference that protects
    # raw artifacts after CI has acknowledged upload.
    referenced = store.verdict_run_ids()
    if referenced is None:
        return 0
    by_tree: dict[str, list[dict]] = {}
    for run in runs:
        by_tree.setdefault(str(run.get("tree") or ""), []).append(run)
    keep: set[str] = set(referenced)
    for group in by_tree.values():
        group.sort(key=run_order_key)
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
                store.write_manifest(run)
            except OSError:
                continue
            shutil.rmtree(directory, ignore_errors=True)
            removed += 1
    return removed


# Settled-row trust (bh-p65vt6): finish_run and abandon_run are the last writes that may change a
# run's lookup fields (bead, phase, branch, tree, command_hash, lifecycle). The SQLite run index
# (modules/work/adapters/run_store_index.py) trusts a completed/abandoned row for selection, so
# any later rewrite of a settled manifest must only attach metadata (summary, priority, memory,
# artifacts), never change those fields.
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
    return _publish_ended(hive, current)


def _publish_ended(hive: str | Path, current: dict) -> dict | None:
    """Publish a run's terminal manifest and drop its liveness pointer."""
    store = run_store(hive)
    if store is None:
        return None
    try:
        store.write_manifest(current)
        store.clear_active(current["run_id"])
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
    # Settles the run like finish_run: see the settled-row trust note above finish_run.
    current = read_run(hive, run_id)
    if current is None or current.get("lifecycle") != "running":
        return None
    current.update(lifecycle="abandoned", verdict="none", reason=reason, finished_at=_now())
    return _publish_ended(hive, current)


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
    store = run_store(hive, create=True)
    if store is None or store.read_run(run_id) is None:
        return None
    return store.record_use(
        {
            "schema": 1,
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
    )


def record_bypass(hive: str | Path, value: dict) -> dict | None:
    """Persist one validation bypass decision without creating a run or verdict pointer.

    Bypasses are gate decisions, not executions.  Their own directory makes that distinction
    structural: readers looking for reusable runs never see these records, while operators retain
    a durable audit trail even though no command or checkout was started.
    """
    store = run_store(hive, create=True)
    return store.record_bypass(value) if store is not None else None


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
    store = run_store(hive)
    if store is None:
        return None
    return store.latest_run(RunQuery(command_hash=command_hash, tree=tree, lifecycle="completed"))


def matching_runs(hive: str | Path, *, tree: str, command_hash: str) -> list[dict]:
    """Every readable manifest for one exact verdict identity.

    The verdict index is derived state, so reconstruction must see red, none, and abandoned
    executions too: a later non-green execution revokes an earlier green pointer.
    """
    store = run_store(hive)
    return store.runs(RunQuery(command_hash=command_hash, tree=tree)) if store is not None else []


def latest_run(hive: str | Path, *, tree: str, command_hash: str) -> dict | None:
    """Newest execution fact for an exact identity, regardless of lifecycle/verdict."""
    query = ValidationQuery(tree, command_hash)

    def latest(selected: ValidationQuery) -> ValidationRecord | None:
        store = run_store(hive)
        value = (
            store.latest_run(RunQuery(command_hash=selected.command_hash, tree=selected.tree))
            if store is not None
            else None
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
    store = run_store(hive)
    if store is None:
        return []
    greens = sorted(
        (
            value
            for value in store.runs(RunQuery(command_hash=command_hash))
            if isinstance(value.get("tree"), str) and is_qualifying_green(value)
        ),
        key=run_order_key,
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
    store = run_store(hive) if wanted else None
    if store is None:
        return {}
    by_command: dict[str, list[dict]] = {}
    for value in store.runs(RunQuery(lifecycle="completed")):
        if (
            value.get("command_hash") in wanted
            and value.get("reason") not in INFRASTRUCTURE_REASONS
            and run_order_key(value)[0] == 1
        ):
            by_command.setdefault(str(value["command_hash"]), []).append(value)
    durations: dict[str, float] = {}
    for command_hash, runs in by_command.items():
        newest = sorted(runs, key=run_order_key, reverse=True)[: max(1, sample)]
        seconds = [s for s in map(_wall_seconds, newest) if s is not None]
        if seconds:
            durations[command_hash] = statistics.median(seconds)
    return durations


def running_runs(
    hive: str | Path, *, bead: str | None = None, tree: str | None = None
) -> list[dict]:
    """Readable active executions, optionally narrowed to one submit subject."""
    store = run_store(hive)
    if store is None:
        return []
    return sorted(
        store.runs(RunQuery(lifecycle="running", bead=bead, tree=tree)), key=run_order_key
    )


def migrate_legacy_active(hive: str | Path) -> int:
    """Import 0.15.1 worktree-keyed markers as derived pointers only.

    A marker is linked only when its embedded ``run_id`` names a running manifest with matching
    ownership.  Otherwise it is ignored: active pointers can never manufacture or contradict
    authoritative lifecycle state.
    """
    store = run_store(hive, create=True)
    return store.migrate_legacy_active() if store is not None else 0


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


def advisory_warning_lines(records: Iterable[dict], refused_runs: Iterable[str] = ()) -> list[str]:
    """Warning lines for every advisory record that is not a pass; empty when all passed.

    Advisory runs never satisfy or refuse a gate, so callers print these and carry on.  The one
    exception is a red a gate refused under ``on_remote_red: fail`` (trust ADR Amendment RR.2):
    a record of a run in ``refused_runs`` (run URLs) says so instead.
    """
    refused = set(refused_runs)
    return [
        f"⚠ {advisory_line(record)} "
        + (
            "(a decided red: the gate failed on it under on_remote_red fail)"
            if record.get("run_url") in refused
            else "(advisory only; gates ignore remote runs)"
        )
        for record in records
        if record.get("outcome") != "pass"
    ]
