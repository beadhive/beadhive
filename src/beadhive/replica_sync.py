"""A fenced replica's pull: fast-forward or reset to the remote, never merge (bh-cwyj6s).

``bd dolt pull`` commits the working set first (``auto-commit before pull``, measured on bd 1.3.4
and again on bd 1.4.0) and then MERGES the remote into local ``main``, which writes a
``Merge branch 'origin/main' into main`` commit. On the writer that is the price of a pull. On a
frame that is not the writer it is pure harm: the replica's ``main`` diverges from the writer's
with commits nobody will ever push, and the divergence surfaces later as a conflict (the factory's
``hl`` replica carried a 2026-11-29 auto-commit that conflicted on adopt; xeno-mac's ``bh`` remote
tip was the same message). A replica has nothing of its own to keep.

Which bh paths pull on a non-writer, all through :meth:`beadhive.engine.Engine.pull_state`:
``bh hive sync remotes`` (pull leg), the host daemon's ``hive.sync`` auto-pull
(:mod:`beadhive.hive_sync_loop`), the claim/resume refresh (``work._pull_state``) and, since this
change, ``bh host adopt`` before it moves anything (:func:`level_before_adopt`).

So on a **fenced replica** — this host is not the hive's writer (:func:`write_policy.off_primary`)
and the hive does not run the ``open`` write policy, whose replicas DO own commits (published to
``refs/dolt/frame/<id>``) — a pull becomes:

1. **Level** against the tracking ref ``<remote>/main``: list local commits not on it
   (``dolt_log('<remote>/main..main')``) and the working set (``dolt_status``).

   * Any commit bd did not make on its own (:func:`bd_owned`) → **refused**, naming the commit;
     nothing is committed, kept, reset or pulled.
   * Otherwise, when there is anything local: the working set is committed
     (:data:`WORKING_SET_MESSAGE`), ``main`` is kept on a dated branch
     ``bh/replica-kept/<UTC stamp>-<hash>`` (local only, never pushed) and reset to the tracking
     ref.

2. **Pull** with bd's own ``bd dolt pull`` (its transport, credentials and fsck allowance) — now a
   fast-forward, since local ``main`` has nothing the remote lacks.
3. **Level again**: should bd still have committed something before its merge (a working set it
   wrote itself), that is kept and reset the same way, so the pull ends level with the remote.

Writers, single-host hives, forwarded checkouts and ``open``-policy replicas keep the plain
``bd dolt pull`` unchanged. Typer-free; the store is the small :class:`Store` port the
:mod:`beadhive.fence_data` engines already satisfy.
"""

from __future__ import annotations

import datetime as dt
import importlib
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import log

#: The dated branches a level keeps local commits on (local only; never pushed).
KEPT_PREFIX = "bh/replica-kept/"
#: The message bh commits a replica's working set with before keeping it.
WORKING_SET_MESSAGE = "bh: replica working set kept before pull"
#: bd's own pre-pull commit (measured: bd 1.3.4 and 1.4.0, committer ``beads``).
BD_AUTO_COMMIT = "auto-commit before pull"

_NAME = re.compile(r"[A-Za-z0-9._-]+")
#: Subjects of commits bd (or this module) makes on a replica without anyone asking: the
#: pre-pull auto-commit, the merge commit a pull writes, the join's own ``bd init`` and the
#: working set this module keeps. Anything else is somebody's work and is never reset.
_BD_OWNED = (
    re.compile(re.escape(BD_AUTO_COMMIT)),
    re.compile(r"Merge branch '[A-Za-z0-9._-]+/main' into main"),
    re.compile(r"bd init"),
    re.compile(re.escape(WORKING_SET_MESSAGE)),
)


class Store(Protocol):
    """What a level needs from the replica's store (:mod:`beadhive.fence_data` engines)."""

    def query(self, sql: str) -> list[dict]: ...

    def execute(self, statements: Sequence[str]) -> None: ...

    def commit(self, message: str) -> bool: ...

    def reset_hard(self, rev: str) -> None: ...


@dataclass(frozen=True)
class LocalCommit:
    """A commit on local ``main`` that the tracking ref does not have."""

    hash: str
    message: str
    committer: str = ""

    @property
    def short(self) -> str:
        return self.hash[:8]

    def describe(self) -> str:
        subject = self.message.strip().splitlines()[0] if self.message.strip() else "(no message)"
        by = f" by {self.committer}" if self.committer else ""
        return f"{self.short} {subject!r}{by}"


class ReplicaRefused(RuntimeError):
    """Local ``main`` carries a commit bd did not make on its own; nothing was touched."""

    def __init__(self, message: str, commits: Sequence[LocalCommit]):
        super().__init__(message)
        self.commits = tuple(commits)


@dataclass(frozen=True)
class Level:
    """What one level did."""

    #: Local commits that were not on the tracking ref (before the working set was committed).
    commits: tuple[LocalCommit, ...] = ()
    #: Whether the working set was dirty (and so committed onto the kept branch).
    dirty: bool = False
    #: The dated branch the local state was kept on; ``""`` when there was nothing to keep.
    kept: str = ""

    @property
    def moved(self) -> bool:
        return bool(self.kept)

    def describe(self, tracking: str) -> str:
        parts = [c.describe() for c in self.commits]
        if self.dirty:
            parts.append("the uncommitted working set")
        return (
            f"replica: kept {', '.join(parts)} on {self.kept}; local main reset to {tracking} "
            "(a replica never merges)"
        )


@dataclass
class _Outcome:
    before: Level | None = None
    after: Level | None = None
    notes: list[str] = field(default_factory=list)


def bd_owned(message: str) -> bool:
    """Whether a commit subject is one bd (or this module) writes on a replica unasked."""
    subject = message.strip().splitlines()[0].strip() if message.strip() else ""
    return any(pattern.fullmatch(subject) for pattern in _BD_OWNED)


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _name(value: str, what: str) -> str:
    if not _NAME.fullmatch(value):
        raise ValueError(f"not a plain {what} name: {value!r}")
    return value


def tracking_ref(remote: str = "origin", branch: str = "main") -> str:
    return f"{_name(remote, 'remote')}/{_name(branch, 'branch')}"


def local_commits(
    store: Store, *, remote: str = "origin", branch: str = "main"
) -> list[LocalCommit]:
    """Commits on local ``branch`` that ``<remote>/<branch>`` does not have (newest first).
    Raises whatever the store raises when the tracking ref does not exist yet."""
    tracking = tracking_ref(remote, branch)
    rows = store.query(
        f"SELECT commit_hash, committer, message FROM dolt_log({_quote(f'{tracking}..{branch}')})"
    )
    return [
        LocalCommit(
            hash=str(row.get("commit_hash") or ""),
            message=str(row.get("message") or ""),
            committer=str(row.get("committer") or ""),
        )
        for row in rows
    ]


def refusal_text(where: str, commits: Sequence[LocalCommit], tracking: str) -> str:
    named = "\n".join(f"    {c.describe()}" for c in commits)
    return (
        f"✗ {where}: this frame is not the hive's writer, and local main carries "
        f"{len(commits)} commit(s) bd did not make on its own:\n{named}\n"
        f"  Nothing was pulled, kept or reset. A replica has nothing of its own to keep, and a "
        f"merge here would diverge from the writer. Land that work through the writer, or move "
        f"it aside yourself (CALL DOLT_BRANCH('<name>', 'main')) and reset main to {tracking} "
        f"(CALL DOLT_RESET('--hard', '{tracking}')); then pull again."
    )


def _stamp(now: dt.datetime) -> str:
    return now.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ")


def level(
    store: Store,
    *,
    remote: str = "origin",
    branch: str = "main",
    where: str = "",
    clock: Callable[[], dt.datetime] | None = None,
) -> Level:
    """Make local ``branch`` exactly ``<remote>/<branch>`` (the tracking ref as it stands — no
    fetch), keeping any local state on a dated branch first.

    Raises :class:`ReplicaRefused` (nothing touched) when a local commit is not bd's own."""
    tracking = tracking_ref(remote, branch)
    commits = local_commits(store, remote=remote, branch=branch)
    foreign = [c for c in commits if not bd_owned(c.message)]
    if foreign:
        raise ReplicaRefused(refusal_text(where or "replica", foreign, tracking), foreign)
    dirty = bool(store.query("SELECT table_name FROM dolt_status"))
    if not commits and not dirty:
        return Level()
    if dirty:
        store.commit(WORKING_SET_MESSAGE)
    head_rows = store.query(f"SELECT hashof({_quote(branch)}) AS h")
    head = str(head_rows[0].get("h") or "") if head_rows else ""
    if not head:
        raise RuntimeError(f"cannot read the head of {branch}; nothing was reset")
    now = (clock or (lambda: dt.datetime.now(dt.UTC)))()
    kept = f"{KEPT_PREFIX}{_stamp(now)}-{head[:8]}"
    store.execute([f"CALL DOLT_BRANCH({_quote(kept)}, {_quote(head)})"])
    store.reset_hard(tracking)
    outcome = Level(commits=tuple(commits), dirty=dirty, kept=kept)
    log.get_logger(__name__).warning(
        "replica_level_kept",
        where=where,
        kept=kept,
        commits=[c.short for c in commits],
        dirty=dirty,
        tracking=tracking,
    )
    return outcome


def _result(pulled, *, stdout_extra: str = "", stderr_extra: str = "", returncode=None):
    stdout = (getattr(pulled, "stdout", "") or "") + stdout_extra
    stderr = (getattr(pulled, "stderr", "") or "") + stderr_extra
    rc = getattr(pulled, "returncode", 1) if returncode is None else returncode
    return subprocess.CompletedProcess(
        args=getattr(pulled, "args", ["bd", "dolt", "pull"]),
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
    )


def refused_result(exc: ReplicaRefused) -> subprocess.CompletedProcess:
    """A failed pull carrying the refusal (``.replica_refused`` is the exception)."""
    result = subprocess.CompletedProcess(
        args=["bd", "dolt", "pull"], returncode=1, stdout="", stderr=f"{exc}\n"
    )
    result.replica_refused = exc
    return result


def pull(
    store: Store,
    run_pull: Callable[[], subprocess.CompletedProcess],
    *,
    remote: str = "origin",
    branch: str = "main",
    where: str = "",
    clock: Callable[[], dt.datetime] | None = None,
) -> subprocess.CompletedProcess:
    """A fenced replica's pull: level, ``run_pull`` (bd's pull, now a fast-forward), level
    again. Returns ``run_pull``'s result with what was kept appended to stdout, or a refusal
    (exit 1, ``.replica_refused`` set) when a local commit is not bd's own."""
    tracking = tracking_ref(remote, branch)
    outcome = _Outcome()
    try:
        outcome.before = level(store, remote=remote, branch=branch, where=where, clock=clock)
    except ReplicaRefused as exc:
        return refused_result(exc)
    except Exception as exc:  # noqa: BLE001 - no tracking ref yet / store unreadable
        outcome.notes.append(
            f"replica: could not level against {tracking} before pulling "
            f"({type(exc).__name__}: {str(exc)[:200]}); levelling after the pull instead"
        )
    pulled = run_pull()
    if getattr(pulled, "returncode", 1) != 0:
        lines = [o.describe(tracking) for o in (outcome.before,) if o and o.moved]
        return _result(pulled, stdout_extra="".join(f"{line}\n" for line in lines))
    try:
        outcome.after = level(store, remote=remote, branch=branch, where=where, clock=clock)
    except ReplicaRefused as exc:
        return _result(pulled, stderr_extra=f"{exc}\n", returncode=1)
    except Exception as exc:  # noqa: BLE001 - the pull itself landed; say the check did not
        outcome.notes.append(
            f"replica: could not check the pull left main level with {tracking} "
            f"({type(exc).__name__}: {str(exc)[:200]})"
        )
    lines = [o.describe(tracking) for o in (outcome.before, outcome.after) if o and o.moved]
    return _result(
        pulled,
        stdout_extra="".join(f"{line}\n" for line in lines),
        stderr_extra="".join(f"⚠ {note}\n" for note in outcome.notes),
    )


# ---- wiring: is this a fenced replica, and its store -------------------------------------


def fenced_replica(hive_dir: Path, cfg: Mapping | None = None) -> bool:
    """Whether this host is NOT the hive's writer and the hive does not run ``open``.

    ``False`` whenever that cannot be decided (no config, unreadable fence): the plain pull,
    exactly as before this change."""
    write_policy = importlib.import_module("beadhive.write_policy")
    try:
        if write_policy.off_primary(cfg=cfg, hive_dir=Path(hive_dir)) is None:
            return False
        policy = write_policy.for_dir(Path(hive_dir), cfg)
    except Exception:  # noqa: BLE001 - undecidable: today's pull
        return False
    return not (policy is not None and policy.open)


def store_for(
    hive_dir: Path,
    *,
    remote: str = "",
    env: Mapping[str, str] | None = None,
    cfg: Mapping | None = None,
) -> Store | None:
    """The replica's store when ``hive_dir`` is a fenced replica with a store on this host,
    else ``None`` (the caller pulls as before). The store lookup is filesystem-only and comes
    first, so a directory with no bd store never reads config."""
    fence_data = importlib.import_module("beadhive.fence_data")
    engine_mod = importlib.import_module("beadhive.engine")
    store = fence_data.engine_for(
        Path(hive_dir),
        remote=remote or "origin",
        env=engine_mod.no_auto_push_env(env),
    )
    if store is None or not fenced_replica(Path(hive_dir), cfg):
        return None
    return store


def level_before_adopt(hive_dir: Path, *, pull: Callable[[Path], object] | None = None) -> str:
    """Bring a fenced replica level with its remote before it adopts the hive (``bh host
    adopt``), so it never takes the writer role carrying a stale auto-commit. A no-op for a
    host that is already the writer, a single-host hive or a directory with no store.

    Raises :class:`ReplicaRefused` (nothing touched) on a local commit that is not bd's own.
    Any other pull failure is returned as text, not raised: the adopt decides from the remote
    it reads itself, and a cut-over adopt resets to the remote head anyway."""
    if pull is None:
        config = importlib.import_module("beadhive.config")
        engine_mod = importlib.import_module("beadhive.engine")
        if store_for(Path(hive_dir)) is None:
            return ""
        result = engine_mod.get_engine(config.load()).pull_state(Path(hive_dir))
    else:
        result = pull(Path(hive_dir))
    refused = getattr(result, "replica_refused", None)
    if refused is not None:
        raise refused
    if getattr(result, "returncode", 0) != 0:
        text = f"{getattr(result, 'stdout', '') or ''}{getattr(result, 'stderr', '') or ''}"
        return text.strip()[:400] or f"pull exited {getattr(result, 'returncode', '?')}"
    return ""
