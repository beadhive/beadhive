"""Surface the advisory remote lane at submit, in ``bh work show`` and at finish (bh-8uqmq8).

The lane (bh-ggzzgt) runs a hive's configured attest keys on GitHub-hosted runners against a
bead's exact submitted commit.  This module is the glue the work verbs call; the composition
(config, paths, the record store) is passed in, so nothing here reads config or touches the
hive's private directories on its own:

* :func:`kick_off` -- after ``bh work submit`` has validated locally and opened its gate, push
  the request for the submitted commit through the configured :class:`RemoteBackend` and record
  the submitted run (:class:`SubmittedRun`, one JSON file per bead under ``runs_dir``).  It does
  NOT wait for the run.  Disabled: nothing is built and nothing is called.
* :func:`refresh` -- poll a recorded run once (never sleeps); when it has completed, fetch its
  verdicts and hand each to ``store`` (``validation_records.ingest_advisory`` bound to the hive)
  so the results become advisory records.  ``show`` and ``finish`` call it.
* :func:`key_states` / :func:`key_line` -- one row per key: ``pass``, a red outcome (``fail``,
  ``error``, ``vacuous``), ``pending`` (the run has not reported yet) or ``missing`` (the run
  completed, or none was recorded, without a result), with the run URL.

Advisory means advisory: no function here raises to its caller for a remote, network, git or
record problem.  Every such problem becomes a note the verb prints as a warning, and the verb
carries on.  Nothing here satisfies, carries or refuses a gate.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from beadhive.modules.config.contracts import RemoteValidationConfig

from ..contracts.remote_backend import RemoteBackend, RunRef
from ..domain.remote_validation import KeyRequest, RemoteRequest, parse_request
from . import remote_backend_gh
from .remote_backend_gh import run_gh
from .remote_push import bounded_git_runner, redact

__all__ = [
    "RED_STATES",
    "RUN_RECORD_SCHEMA",
    "KeyState",
    "LaneResult",
    "SubmittedRun",
    "backend_for",
    "failure_text",
    "LEGACY_SWEEP_STAMP",
    "PRUNE_STAMP",
    "kick_off",
    "key_line",
    "key_states",
    "load_run",
    "missing_line",
    "prune_if_due",
    "not_sent_line",
    "refresh",
    "resolve_config",
    "run_line",
    "save_run",
]

#: The submitted-run record's schema number (``<runs_dir>/<bead>.json``).
RUN_RECORD_SCHEMA = 1
#: Key states that warn: a red result, or no result where one was expected.
RED_STATES = frozenset({"fail", "error", "vacuous", "missing"})
#: Worst first: the state a key with several shards takes from its shards.
_SEVERITY = ("error", "fail", "vacuous", "missing", "pending", "pass")
_ADVISORY_ONLY = "(advisory only; gates ignore remote runs)"


def resolve_config(
    global_section: Mapping | None, hive_section: Mapping | None
) -> RemoteValidationConfig:
    """The effective ``work.validation_remote``: the hive's fields over the global ones.

    A layer may carry only part of the section (a fleet default with ``repository``, a hive
    overlay with ``enabled`` and ``keys``), so the merge is per field.  Raises ``ValueError``
    (pydantic's) when the merged section is invalid; callers treat that as "not started"."""
    merged = {**dict(global_section or {}), **dict(hive_section or {})}
    return RemoteValidationConfig.model_validate(merged)


def backend_for(config: RemoteValidationConfig, *, repo: Path, workdir: Path) -> RemoteBackend:
    """The configured backend.  The one seam the verbs build a backend through (tests swap it
    for ``FakeRemoteBackend``); ``gh-actions`` is the only backend today."""
    gh_timeout = float(config.gh_timeout_seconds)
    return remote_backend_gh.GhActionsBackend(
        config=config,
        repo=repo,
        workdir=workdir,
        git=bounded_git_runner(
            float(config.git_timeout_seconds), float(config.push_timeout_seconds)
        ),
        gh=lambda args: run_gh(args, timeout=gh_timeout),
    )


@dataclass(frozen=True)
class SubmittedRun:
    """What a submit recorded about the run it started: the ref, the keys, where it got to.

    ``ref`` is the backend's :class:`RunRef` (validate ref + wrapper sha W; ``run_id`` once a
    poll has found the run).  ``state`` is the last polled state, ``conclusion`` the completed
    run's, ``ingested`` whether its verdicts are in the advisory store, and ``note`` the last
    problem seen (printed as a warning, never raised)."""

    ref: RunRef
    keys: tuple[KeyRequest, ...]
    submitted_at: str
    state: str = "queued"
    conclusion: str | None = None
    ingested: bool = False
    note: str = ""

    @property
    def bead(self) -> str:
        return self.ref.bead

    @property
    def location(self) -> str:
        """The run URL once the run is found, else the validate ref it will run on."""
        return self.ref.run_url or self.ref.ref

    def to_json(self) -> dict:
        ref = self.ref
        return {
            "schema": RUN_RECORD_SCHEMA,
            "ref": {
                "backend": ref.backend,
                "repository": ref.repository,
                "ref": ref.ref,
                "head_sha": ref.head_sha,
                "commit": ref.commit,
                "tree": ref.tree,
                "bead": ref.bead,
                "run_id": ref.run_id,
                "run_attempt": ref.run_attempt,
            },
            "keys": [{"key": item.key, "shards": item.shards} for item in self.keys],
            "submitted_at": self.submitted_at,
            "state": self.state,
            "conclusion": self.conclusion,
            "ingested": self.ingested,
            "note": self.note,
        }

    @classmethod
    def from_json(cls, value: Mapping) -> SubmittedRun:
        if value.get("schema") != RUN_RECORD_SCHEMA:
            raise ValueError(f"submitted-run record schema is not {RUN_RECORD_SCHEMA}")
        keys = tuple(KeyRequest(str(item["key"]), int(item["shards"])) for item in value["keys"])
        return cls(
            ref=RunRef(**value["ref"]),
            keys=keys,
            submitted_at=str(value["submitted_at"]),
            state=str(value.get("state") or "queued"),
            conclusion=value.get("conclusion"),
            ingested=bool(value.get("ingested")),
            note=str(value.get("note") or ""),
        )


@dataclass(frozen=True)
class LaneResult:
    """What :func:`kick_off` did: the recorded run (``None`` when nothing was started) and the
    lines the verb prints (``warnings`` on stderr)."""

    run: SubmittedRun | None = None
    lines: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def _run_path(runs_dir: Path, bead: str) -> Path:
    return Path(runs_dir) / f"{bead}.json"


def save_run(runs_dir: Path, run: SubmittedRun, *, name: str = "") -> Path:
    """Write ``run`` atomically as ``<runs_dir>/<name>.json`` (a resubmit replaces it).

    ``name`` defaults to the run's bead; a batch records its one run under every member."""
    name = name or run.bead
    path = _run_path(runs_dir, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(run.to_json(), handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def load_run(runs_dir: Path | None, bead: str) -> SubmittedRun | None:
    """The run the bead's latest submit recorded, or ``None`` (none, unreadable or malformed)."""
    if runs_dir is None:
        return None
    try:
        return SubmittedRun.from_json(json.loads(_run_path(runs_dir, bead).read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def kick_off(
    config: RemoteValidationConfig,
    *,
    bead: str,
    commit: str,
    tree: str,
    requester: str,
    runs_dir: Path | None,
    backend: Callable[[], RemoteBackend],
    now: Callable[[], str] = _now,
    also_record: Sequence[str] = (),
    integration_branch: str = "main",
) -> LaneResult:
    """Start the advisory run for ``bead``'s submitted ``commit`` (tree ``tree``); never wait.

    ``also_record`` names further beads the same run is recorded under: a batch submit pushes
    one validate ref (named for its first member) and records it for every member.
    ``integration_branch`` is the hive's own, which the effective ``ref_base`` must clear.

    Disabled: returns an empty result having built no backend and called nothing.  An enabled
    section with problems, a request that does not validate, a backend or push failure, or a
    record that cannot be written: a warning, nothing raised.  ``backend`` is a factory so a
    disabled lane never constructs one."""
    if not config.enabled:
        return LaneResult()
    problems = config.problems(integration_branch=integration_branch)
    if problems:
        return LaneResult(warnings=(_not_started("; ".join(problems)),))
    if runs_dir is None:
        return LaneResult(warnings=(_not_started("this hive has no git-private directory"),))
    keys = tuple(KeyRequest(key, config.shard_count(key)) for key in config.keys)
    request = RemoteRequest(
        tree=tree,
        commit=commit,
        bead=bead,
        requester=requester or "bh",
        keys=keys,
        max_parallel=config.max_parallel,
    )
    try:
        parse_request(request.to_json())  # the request schema, before anything is pushed
        ref = backend().submit(request)
    except Exception as exc:  # noqa: BLE001 -- advisory: every failure is a warning
        return LaneResult(warnings=(_not_started(failure_text(exc)),))
    run = SubmittedRun(ref=ref, keys=keys, submitted_at=now())
    try:
        for name in dict.fromkeys((bead, *also_record)):
            save_run(runs_dir, run, name=name)
    except Exception as exc:  # noqa: BLE001 -- the push already happened: never "not started"
        return LaneResult(
            run=run,
            lines=(_started_line(run),),
            warnings=(
                f"⚠ advisory lane: pushed {run.ref.ref}, but the run record was not saved, so "
                f"`bh work show {bead}` cannot list it: {failure_text(exc)} {_ADVISORY_ONLY}",
            ),
        )
    return LaneResult(run=run, lines=(_started_line(run),))


#: The stamp file (in the runs directory) recording when this host last pruned the remote.
PRUNE_STAMP = "prune.stamp"
#: The stamp file recording when this host's one-window legacy sweep began (bh-am7yv4): the
#: automatic prune also deletes the lane's wrappers under the legacy base ``refs/heads/validate/``
#: until ``prune_after_days`` after this moment, then never again.
LEGACY_SWEEP_STAMP = "legacy-sweep.stamp"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _stamp_age_ok(stamp: Path, *, now: datetime, interval: timedelta) -> bool:
    """True when no readable stamp is younger than ``interval``."""
    try:
        last = datetime.fromisoformat(stamp.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return now - last >= interval


def _legacy_window_open(stamp: Path, *, now: datetime, window: timedelta) -> bool:
    """Whether the one-window legacy sweep still runs: its stamp (written at the first prune
    that reads it, so the window starts at the first prune after the upgrade) is younger than
    ``window``.  An unreadable stamp restarts the window; one that cannot be written closes it,
    so a host that cannot record the window never sweeps unbounded."""
    try:
        began = datetime.fromisoformat(stamp.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        try:
            stamp.write_text(now.isoformat() + "\n", encoding="utf-8")
        except OSError:
            return False
        return True
    if began.tzinfo is None:
        began = began.replace(tzinfo=UTC)
    return now - began < window


def prune_if_due(
    config: RemoteValidationConfig,
    *,
    runs_dir: Path | None,
    backend: Callable[[], RemoteBackend],
    now: Callable[[], datetime] = _utcnow,
    integration_branch: str = "main",
) -> LaneResult:
    """Prune expired validate refs from the remote, at most once per ``prune_interval_hours``.

    The stamp (:data:`PRUNE_STAMP` in ``runs_dir``) is written BEFORE the prune is attempted, so
    a failing remote is retried at the next interval, not at every submit; when it cannot be
    written nothing is pruned.  Only the backend's own validate prefix is ever deleted from
    (``remote_push.prune_validate_refs``), plus, for one ``prune_after_days`` window after the
    first prune that keeps :data:`LEGACY_SWEEP_STAMP`, the lane's own wrappers under the legacy
    base (``remote_push.sweep_legacy_refs``, bh-am7yv4).  Never raises: a failure is a warning in
    the result.  Disabled, no ``runs_dir``, a backend without ``prune`` or a recent stamp: a
    no-op, and so is a section with problems against the hive's ``integration_branch``."""
    if (
        not config.enabled
        or runs_dir is None
        or config.problems(integration_branch=integration_branch)
    ):
        return LaneResult()
    stamp = runs_dir / PRUNE_STAMP
    moment = now()
    if not _stamp_age_ok(stamp, now=moment, interval=timedelta(hours=config.prune_interval_hours)):
        return LaneResult()
    try:
        lane = backend()
        prune = getattr(lane, "prune", None)
        if not callable(prune):
            return LaneResult()
        runs_dir.mkdir(parents=True, exist_ok=True)
        stamp.write_text(moment.isoformat() + "\n", encoding="utf-8")
        legacy = _legacy_window_open(
            runs_dir / LEGACY_SWEEP_STAMP,
            now=moment,
            window=timedelta(days=config.prune_after_days),
        )
        gone = prune(legacy=True) if legacy else prune()
    except Exception as exc:  # noqa: BLE001 -- advisory: a prune failure is a warning
        return LaneResult(
            warnings=(
                f"⚠ advisory lane: could not prune validate refs: {failure_text(exc)} "
                f"{_ADVISORY_ONLY}",
            )
        )
    if not gone:
        return LaneResult()
    return LaneResult(lines=(f"· advisory lane: pruned {len(gone)} expired validate ref(s)",))


def _started_line(run: SubmittedRun) -> str:
    names = ", ".join(
        item.key if item.shards == 1 else f"{item.key}×{item.shards}" for item in run.keys
    )
    return (
        f"· advisory lane: pushed {run.ref.ref} @ {run.ref.head_sha[:12]} for {run.ref.commit[:12]}"
        f" ({names}); not waiting — `bh work show {run.bead}` lists the results {_ADVISORY_ONLY}"
    )


def _not_started(why: str) -> str:
    return f"⚠ advisory lane not started: {why} {_ADVISORY_ONLY}"


def failure_text(exc: BaseException) -> str:
    """``exc`` as one warning-safe line: URL userinfo redacted, at most 500 characters."""
    text = str(exc).strip() or type(exc).__name__
    return redact(text)[:500]


def refresh(
    run: SubmittedRun,
    *,
    backend: Callable[[], RemoteBackend],
    store: Callable[[Mapping, Sequence[Path]], object],
    runs_dir: Path | None = None,
    name: str = "",
) -> SubmittedRun:
    """Poll ``run`` once; once it has completed, fetch its verdicts and ``store`` each one.

    Already ingested: returned as is, nothing called.  Never sleeps and never raises: a backend
    or store failure is recorded in ``note``.  With ``runs_dir`` the updated record is saved (as
    ``name``, default the run's bead: a batch member's own copy of the shared run)."""
    if run.ingested:
        return run
    try:
        lane = backend()
        status = lane.poll(run.ref)
        updated = replace(run, ref=status.run, state=status.state, note="")
        if status.completed:
            updated = replace(updated, conclusion=status.conclusion)
            results = getattr(lane, "results", None)  # gh-actions: one verdict per shard
            verdicts = results(status.run) if callable(results) else lane.fetch(status.run)
            refused = []
            for verdict in verdicts:
                try:
                    store(dict(verdict.verdict), list(verdict.junit_paths))
                except Exception as exc:  # noqa: BLE001 -- one bad verdict never hides the rest
                    refused.append(f"{verdict.shard.label}: {failure_text(exc)}")
            note = f"verdict(s) not stored: {'; '.join(refused)}" if refused else ""
            updated = replace(updated, ingested=True, note=note)
    except Exception as exc:  # noqa: BLE001 -- advisory: a failed poll is a note
        updated = replace(run, note=f"could not refresh the run: {failure_text(exc)}")
    if runs_dir is not None:
        try:
            save_run(runs_dir, updated, name=name)
        except OSError:
            pass
    return updated


@dataclass(frozen=True)
class KeyState:
    """One key's advisory state: ``pass``, ``fail``, ``error``, ``vacuous``, ``pending`` or
    ``missing``; the run URL (or validate ref) to look at; and the JUnit tally/shard detail."""

    key: str
    state: str
    location: str
    detail: str = ""
    shards: int = 1
    reported: int = 0
    red_shards: tuple[int, ...] = field(default_factory=tuple)

    @property
    def red(self) -> bool:
        return self.state in RED_STATES


def _tally(records: Iterable[Mapping]) -> str:
    totals = {"failed": 0, "errors": 0, "skipped": 0, "tests": 0}
    for record in records:
        junit = record.get("junit") or {}
        for name in totals:
            value = junit.get(name, 0)
            totals[name] += value if type(value) is int else 0
    return (
        f"{totals['failed']} failed, {totals['errors']} errors, "
        f"{totals['skipped']} skipped of {totals['tests']}"
    )


def _worst(states: Iterable[str]) -> str:
    ranked = [state for state in _SEVERITY if state in set(states)]
    return ranked[0] if ranked else "missing"


def key_states(
    records: Iterable[Mapping],
    run: SubmittedRun | None = None,
    *,
    tree: str | None = None,
) -> list[KeyState]:
    """One :class:`KeyState` per key, worst shard wins.

    With ``run``, the keys are the run's (in request order) and only records of the run's tree
    and shard split count; a key whose shards have not all reported is ``pending`` while the run
    is still going and ``missing`` once it completed.  Without ``run``, the keys are those of the
    stored records (of ``tree`` when given), each judged on the shards it has."""
    if run is not None:
        tree = run.ref.tree
    rows = [record for record in records if tree is None or record.get("tree") == tree]
    if run is not None:
        plan = [(item.key, item.shards) for item in run.keys]
    else:
        counts: dict[str, int] = {}
        for record in rows:
            counts.setdefault(str(record["key"]), int(record["shard"]["count"]))
        plan = sorted(counts.items())
    out = []
    for key, shards in plan:
        mine = [
            record
            for record in rows
            if record.get("key") == key and record["shard"]["count"] == shards
        ]
        by_index = {int(record["shard"]["index"]): record for record in mine}
        outcomes = [str(record.get("outcome")) for record in by_index.values()]
        red = tuple(
            sorted(index for index, record in by_index.items() if record.get("outcome") != "pass")
        )
        if len(by_index) < shards and run is not None:
            outcomes.append("pending" if run.state != "completed" else "missing")
        state = _worst(outcomes)
        urls = [str(record.get("run_url")) for record in mine if record.get("run_url")]
        location = urls[0] if urls else run.location if run is not None else ""
        detail = _tally(by_index.values()) if by_index else ""
        if run is not None and state == "pending":
            detail = f"run {run.state}" + (f"; {detail}" if detail else "")
        if shards > 1:
            reported = f"{len(by_index)}/{shards} shards in"
            if red:
                reported += f", red: {', '.join(str(index) for index in red)}"
            detail = f"{reported}; {detail}" if detail else reported
        out.append(KeyState(key, state, location, detail, shards, len(by_index), red))
    return out


def key_line(state: KeyState, *, subject: str = "") -> str:
    """The printed line for one key.  Red (fail / error / vacuous / missing): a ``⚠`` warning
    naming the key and the run URL.  Otherwise an indented status line.  ``subject`` (a bead
    id, ``container tip ...``) is appended in brackets."""
    detail = f" ({state.detail})" if state.detail else ""
    location = f" — {state.location}" if state.location else ""
    where = f" [{subject}]" if subject else ""
    text = f"advisory {state.key}: {state.state.upper()}{detail}{location}{where}"
    return f"⚠ {text} {_ADVISORY_ONLY}" if state.red else f"  {text}"


def missing_line(subject: str, why: str) -> str:
    """The one warning for a subject with no advisory result at all while the lane is on."""
    return f"⚠ advisory [{subject}]: MISSING — {why} {_ADVISORY_ONLY}"


def not_sent_line(subject: str) -> str:
    """The info line (not a warning) for a subject the lane was never asked to run, such as a
    container tip: nothing pushes it, so the absence of a result is the normal case."""
    return f"· {subject}: not sent to the advisory lane {_ADVISORY_ONLY}"


def run_line(run: SubmittedRun) -> str:
    """The header line for a recorded run: where it is and how far it got."""
    state = run.state + (f": {run.conclusion}" if run.conclusion else "")
    note = f" — {run.note}" if run.note else ""
    return (
        f"remote lane run for {run.bead} @ {run.ref.commit[:12]} ({state}) — {run.location}{note}"
    )
