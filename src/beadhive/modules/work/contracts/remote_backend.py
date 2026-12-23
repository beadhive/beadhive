"""The advisory remote-validation backend port (bh-ggzzgt.3): RemoteBackend, RunRef, RunStatus.

A :class:`RemoteBackend` runs a ``RemoteRequest`` (``modules.work.domain.remote_validation``)
somewhere else and brings its results back.  It has four operations and no others:

* ``submit(request) -> RunRef`` makes the request visible to the remote (for ``gh-actions``:
  commit the request file as the wrapper commit W on the candidate C = ``request.commit`` and
  push W to the validate ref, bh-ggzzgt.4) and returns a :class:`RunRef` naming what a run will
  be found by: ``head_sha`` is W, ``commit``/``tree`` are C's.  The run itself usually does not
  exist yet, so ``run_id`` / ``run_attempt`` are ``None``.
* ``poll(ref) -> RunStatus`` reports where the run is (:data:`RUN_STATES`).  While
  ``ref.run_id`` is ``None`` it looks the run up by ``(repository, ref, head_sha=W, event
  push, workflow name)`` -- the validate workflow's ``name:``, so no other workflow's run on
  the ref matches -- and returns a ``RunStatus`` whose ``run`` carries the run id and its
  LATEST attempt once found.  Once ``ref.run_id`` is set, ``poll`` and ``fetch`` use that id
  directly and never look the run up again.  A run not visible yet is ``queued``.  Polling
  never blocks, never sleeps and is idempotent: the caller owns the wait and its clock.
* ``fetch(ref) -> list[RemoteVerdict]`` downloads, for a completed run, every shard's verdict
  JSON and JUnit reports and every sharded key's collect document (the artifacts named by
  :func:`~beadhive.modules.work.domain.remote_validation.artifact_name`).  Before completion it
  raises :class:`RemoteRunNotComplete`.  A shard whose verdict artifact is missing is simply
  absent; :func:`missing_shards` names those against the request.  A fetched verdict for which
  :func:`verdict_identity_problem` is not ``None`` is refused (not returned, never ingested).
  Then, for EVERY key with more than one shard, ``fetch`` MUST call :func:`reconcile_shards`
  with that key's collect document (``None`` when its artifact is missing) and its remaining
  verdicts; on any problem it returns each of that key's verdicts as :func:`unreconciled`
  (the problems attached; outcome ``error`` unless the shard genuinely failed), so ingesting
  them records an ``error`` (or ``fail``) advisory record for every shard of the key -- a shard
  set that does not reconcile is never green.
* ``cancel(ref) -> None`` (routing ADR D8) asks the remote to stop the run, so fail-fast and
  timeouts free remote slots.  It is idempotent: cancelling a run that is already cancelled or
  has completed changes nothing, and never raises for that.  Cancellation is asynchronous: the
  run reaches ``completed`` with conclusion ``cancelled`` on a later ``poll`` (unless it
  completed first), and ``fetch`` then returns whatever verdicts were uploaded before it
  stopped (often none; :func:`missing_shards` names the rest).  A backend that cannot cancel
  raises :class:`RemoteCancelUnsupported`, and the caller abandons the run instead -- the run
  finishes on its own and the gate reads no result of it.  An unknown ref is a
  :class:`RemoteBackendError`, as for every operation.

**Run identity** (bh-dv4eo Recommendation item 6).  A run is ``(repository, run_id)``; its URL
is ``remote_validation.run_url(repository, run_id)`` -- the one canonical form the runner writes
into every verdict, never attempt-qualified -- and :attr:`RunRef.run_url` derives it, so the two
compare equal as strings.  A re-run keeps the id and bumps the attempt: ``RunRef.run_attempt``
is the latest attempt ``poll`` saw, and a verdict's optional ``run_attempt`` the attempt that
wrote it.  **Any attempt of the correlated run id counts**: a verdict belongs to the run when its
``run_url`` is the run's and its ``run_attempt`` (when present) is ``1..ref.run_attempt``.
Where two attempts uploaded the same shard (or collect document), ``fetch`` returns the higher
attempt's; one without ``run_attempt`` ranks below every numbered attempt.

**Shard reconciliation** (bh-dv4eo Recommendation item 6) is by COUNTS: :func:`reconcile_shards`
checks the shard indexes, the missing shards and that the shards' JUnit test counts sum to the
collect document's ``collected.selected``.  That the shards are pairwise disjoint is not
visible in counts; the workflow (bh-d0q7vs) proves it in its own lane.

Verdicts stay in their wire form: the verdict JSON object plus local JUnit paths, which are
exactly the two arguments of bh-euyxw3's ``beadhive.validation_records.ingest_advisory`` (and of
``build_advisory_record``).  The advisory record model and store are that module's, unchanged
and not redefined here.  Every result is ADVISORY and never satisfies a gate.

The in-memory implementation for tests is
``beadhive.modules.work.application.remote_backend_fake.FakeRemoteBackend``; the conformance
scenarios every backend must pass are ``tests/harness/remote_backend_conformance.py``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from ..domain.advisory_verdict import AdvisoryInputError, counts_problem, parse_advisory_verdict
from ..domain.remote_validation import (
    VERDICT_COUNT_FIELDS,
    ArtifactName,
    CollectDocumentError,
    KeyRequest,
    RemoteRequest,
    is_name,
    is_object_id,
    is_repository,
    parse_collect,
    run_url,
)

__all__ = [
    "CONCLUSIONS",
    "RUN_STATES",
    "Conclusion",
    "RemoteBackend",
    "RemoteBackendError",
    "RemoteCancelUnsupported",
    "RemoteRunNotComplete",
    "RemoteRunUnobserved",
    "RemoteVerdict",
    "RunRef",
    "RunState",
    "RunStatus",
    "missing_shards",
    "reconcile_shards",
    "unreconciled",
    "verdict_identity_problem",
]

RunState = Literal["queued", "running", "completed"]
#: In order: a run only ever moves forward through these.
RUN_STATES: tuple[RunState, ...] = ("queued", "running", "completed")
#: A completed run's conclusion.  ``gh-actions`` maps GitHub's ``success``, ``failure``,
#: ``cancelled`` and ``timed_out`` to themselves and every other conclusion (``startup_failure``,
#: ``action_required``, ``stale``, ``neutral``, ``skipped``) to ``error``.
Conclusion = Literal["success", "failure", "cancelled", "timed_out", "error"]
CONCLUSIONS: tuple[Conclusion, ...] = ("success", "failure", "cancelled", "timed_out", "error")


class RemoteBackendError(RuntimeError):
    """The backend could not do what was asked (unknown ref, transport failure, bad artifact)."""


class RemoteRunNotComplete(RemoteBackendError):
    """``fetch`` was called before the run completed."""


class RemoteCancelUnsupported(RemoteBackendError):
    """This backend cannot cancel a run; the caller abandons it instead (routing ADR D2)."""


class RemoteRunUnobserved(RemoteBackendError):
    """A dispatch was ACCEPTED but its run could not be found or verified (bh-71xzhx).

    Unobserved is not proof that nothing ran: the run may still appear and fail.  The router
    treats it as a post-execution 75 (routing ADR D7) -- never retried on another remote; the
    route ledger keeps the request so a later pass can ingest the run as advisory."""


@dataclass(frozen=True)
class RunRef:
    """Everything correlation needs to find, name and attribute one remote run.

    ``repository`` is ``owner/name``; ``ref`` the full validate ref (``validate_ref_name``);
    ``head_sha`` the wrapper commit W that ref points at (the run's head sha, what correlation
    finds the run by); ``commit`` the candidate C (W's only parent, ``request.commit``) and
    ``tree`` C's tree -- what every verdict must name; ``bead`` echoes the request.  ``run_id``
    and ``run_attempt`` (the latest attempt seen) are ``None`` until the run is found.
    """

    backend: str
    repository: str
    ref: str
    head_sha: str
    commit: str
    tree: str
    bead: str
    run_id: int | None = None
    run_attempt: int | None = None

    def __post_init__(self) -> None:
        if not is_name(self.backend):
            raise ValueError(f"RunRef backend is not a name: {self.backend!r}")
        if not is_repository(self.repository):
            raise ValueError(f"RunRef repository must be owner/name: {self.repository!r}")
        if not self.ref.startswith("refs/"):
            raise ValueError(f"RunRef ref must be a full ref: {self.ref!r}")
        if not all(is_object_id(value) for value in (self.head_sha, self.commit, self.tree)):
            raise ValueError("RunRef head_sha, commit and tree must be 40/64-hex git object ids")
        if not is_name(self.bead):
            raise ValueError(f"RunRef bead is not a bead id: {self.bead!r}")
        if (self.run_id is None) != (self.run_attempt is None):
            raise ValueError("RunRef run_id and run_attempt are known together or not at all")
        if self.run_id is not None and not (
            type(self.run_id) is int
            and self.run_id >= 1
            and type(self.run_attempt) is int
            and self.run_attempt >= 1
        ):
            raise ValueError("RunRef run_id and run_attempt must be positive integers")

    @property
    def run_url(self) -> str | None:
        """The run's canonical URL (``remote_validation.run_url``), ``None`` until found."""
        return None if self.run_id is None else run_url(self.repository, self.run_id)

    def same_request(self, other: RunRef) -> bool:
        """Whether ``other`` names the same submitted request (ignoring the run and attempt)."""
        return replace(self, run_id=None, run_attempt=None) == replace(
            other, run_id=None, run_attempt=None
        )

    def with_run(self, run_id: int, run_attempt: int = 1) -> RunRef:
        """This ref with its run found, at its latest attempt ``run_attempt``."""
        return replace(self, run_id=run_id, run_attempt=run_attempt)


@dataclass(frozen=True)
class RunStatus:
    """One poll's answer: the state, the conclusion once completed, and the (enriched) ref."""

    state: RunState
    run: RunRef
    conclusion: Conclusion | None = None

    def __post_init__(self) -> None:
        if self.state not in RUN_STATES:
            raise ValueError(f"RunStatus state must be one of {RUN_STATES}: {self.state!r}")
        if (self.state == "completed") != (self.conclusion is not None):
            raise ValueError("RunStatus has a conclusion exactly when it is completed")
        if self.conclusion is not None and self.conclusion not in CONCLUSIONS:
            raise ValueError(f"RunStatus conclusion must be one of {CONCLUSIONS}")

    @property
    def completed(self) -> bool:
        return self.state == "completed"


@dataclass(frozen=True)
class RemoteVerdict:
    """One fetched shard: its verdict JSON object (wire form) and its local JUnit reports.

    ``validation_records.ingest_advisory(hive, v.verdict, v.junit_paths)`` stores it as
    bh-euyxw3's advisory record; ``build_advisory_record`` builds that record without storing.
    ``problems`` is empty unless ``fetch`` forced the outcome to ``error`` because the shard's
    key did not reconcile (:func:`unreconciled`); it says why.  ``verdict_v2`` is the shard's
    ``verdict-v2-<label>.json`` in the same downloaded verdict artifact, where the backend has
    one (``None``: none), which a decided remote red compares with the signed shard digests
    (trust ADR Amendment RR, item 4).
    """

    shard: ArtifactName
    verdict: Mapping
    junit_paths: tuple[Path, ...] = ()
    problems: tuple[str, ...] = ()
    verdict_v2: Path | None = None


def missing_shards(
    request: RemoteRequest, verdicts: Iterable[RemoteVerdict]
) -> tuple[ArtifactName, ...]:
    """The request's shards (verdict artifact names) for which no verdict was fetched."""
    found = {verdict.shard.sibling("verdict") for verdict in verdicts}
    return tuple(shard for shard in request.shards() if shard not in found)


def verdict_identity_problem(ref: RunRef, verdict: Mapping) -> str | None:
    """Why a fetched verdict does not belong to ``ref``'s run and candidate, or ``None``.

    The client-side fail-closed check of bh-dv4eo Recommendation item 6: the verdict must name
    the candidate C (``sha`` == ``ref.commit``, ``tree`` == ``ref.tree``; never the wrapper W),
    the run (``run_url`` == ``ref.run_url``; an attempt-qualified or other run's URL is refused)
    at one of its attempts (``run_attempt``, when present, ``1..ref.run_attempt``), the backend,
    and the bead when it names one.  ``ref`` must have its run found.
    """
    if ref.run_id is None or ref.run_attempt is None:
        return "the run has not been found (RunRef.run_id is None)"
    if verdict.get("sha") != ref.commit:
        return f"verdict sha {verdict.get('sha')!r} is not the candidate commit {ref.commit}"
    if verdict.get("tree") != ref.tree:
        return f"verdict tree {verdict.get('tree')!r} is not the candidate tree {ref.tree}"
    if verdict.get("run_url") != ref.run_url:
        return f"verdict run_url {verdict.get('run_url')!r} is not the run {ref.run_url}"
    attempt = verdict.get("run_attempt")
    if attempt is not None and not (type(attempt) is int and 1 <= attempt <= ref.run_attempt):
        return f"verdict run_attempt {attempt!r} is not an attempt 1..{ref.run_attempt} of the run"
    if verdict.get("backend") != ref.backend:
        return f"verdict backend {verdict.get('backend')!r} is not {ref.backend!r}"
    if verdict.get("bead") not in (None, ref.bead):
        return f"verdict bead {verdict.get('bead')!r} is not {ref.bead!r}"
    return None


def reconcile_shards(
    ref: RunRef,
    key: KeyRequest,
    collect: Mapping | None,
    verdicts: Iterable[RemoteVerdict],
) -> tuple[str, ...]:
    """Why ``key``'s fetched shards do not reconcile with its collect document; empty if they do.

    Pure and fail-closed.  ``collect`` is the key's fetched collect document (``None`` when its
    ``collect-<key>-of-<count>`` artifact is missing); ``verdicts`` are the run's verdicts that
    passed :func:`verdict_identity_problem`; a key's verdicts are those whose artifact names it
    (``RemoteVerdict.shard.key``, the same selection :func:`unreconciled` is applied by), and
    one whose JSON names another key or shard than its artifact is a problem.  A problem is reported
    when the collect document is missing, does not parse (``parse_collect``), does not name
    ``ref``'s candidate and run (:func:`verdict_identity_problem`, applied to it unchanged),
    names another key or shard count, or reports ``error``; when the key's verdict shards are
    not exactly ``1..key.shards`` (a shard of another count, or an index fetched twice); when
    a shard is missing; when a verdict does not parse or has no JUnit ``counts``; when the key
    collected no test at all (``collected.selected`` 0: a vacuous key); or when the shards'
    JUnit test counts (passed + failed + skipped + errors each) do not sum to
    ``collected.selected``.  The counts are the verdicts' own; ingest cross-checks them against
    the JUnit reports.  This reconciles COUNTS only: disjointness is the workflow's to prove.
    """
    name = f"{key.key} ({key.shards} shards)"
    problems: list[str] = []
    selected: int | None = None
    if collect is None:
        problems.append(f"{name}: no collect document (artifact collect-{key.key}-of-{key.shards})")
    else:
        try:
            parsed = parse_collect(dict(collect))
        except CollectDocumentError as exc:
            problems.append(f"{name}: {exc}")
        else:
            identity = verdict_identity_problem(ref, collect)
            if identity is not None:
                problems.append(f"{name}: collect document {identity.removeprefix('verdict ')}")
            if parsed["key"] != key.key:
                problems.append(f"{name}: collect document names key {parsed['key']!r}")
            if parsed["shards"] != key.shards:
                problems.append(
                    f"{name}: collect document was planned for {parsed['shards']} shards"
                )
            if parsed["collected"] is None:
                problems.append(f"{name}: the collect job reported error (nothing collected)")
            elif parsed["collected"]["selected"] == 0:
                problems.append(f"{name}: the key collected 0 tests (vacuous)")
            elif not problems:
                selected = parsed["collected"]["selected"]
    seen: list[int] = []
    tests = 0
    counted = True
    for fetched in verdicts:
        if fetched.shard.key != key.key:
            continue
        try:
            verdict = parse_advisory_verdict(dict(fetched.verdict))
        except AdvisoryInputError as exc:
            problems.append(f"{name}: {exc}")
            counted = False
            continue
        index, count = verdict["shard"]["index"], verdict["shard"]["count"]
        artifact = fetched.shard.sibling("verdict")
        if (verdict["key"], index, count) != (artifact.key, artifact.index, artifact.count):
            problems.append(f"{name}: artifact {artifact} holds the verdict of another shard")
            counted = False
            continue
        if count != key.shards:
            problems.append(f"{name}: shard {index}/{count} is not one of 1..{key.shards}")
            continue
        if index in seen:
            problems.append(f"{name}: shard {index} was fetched twice")
        seen.append(index)
        if verdict["counts"] is None:
            if counts_problem(verdict, key.key) is not None:
                problems.append(f"{name}: shard {index} has no JUnit counts")
                counted = False
            else:  # a declared non-pytest key: nothing to count, so nothing to reconcile
                counted = False
        else:
            tests += sum(verdict["counts"][field] for field in VERDICT_COUNT_FIELDS)
    absent = [index for index in range(1, key.shards + 1) if index not in seen]
    if absent:
        problems.append(f"{name}: missing shard(s) {', '.join(map(str, absent))}")
    if selected is not None and counted and not absent and tests != selected:
        problems.append(f"{name}: the shards ran {tests} tests but the key collected {selected}")
    return tuple(problems)


def unreconciled(verdict: RemoteVerdict, problems: Iterable[str]) -> RemoteVerdict:
    """``verdict`` as ``fetch`` returns it for a key that did not reconcile; never green.

    A genuine ``fail`` keeps its outcome and exit code: the shard failed whether or not the
    key's shards reconcile, and that signal is not weakened to ``error``.  Any other outcome is
    forced to ``error`` with ``exit_code`` null (so ``ingest_advisory`` records ``error``); the
    verdict JSON keeps every other field.  ``problems`` says why either way.
    """
    if verdict.verdict.get("outcome") == "fail":
        return replace(verdict, problems=tuple(problems))
    body = {**verdict.verdict, "outcome": "error", "exit_code": None}
    return replace(verdict, verdict=body, problems=tuple(problems))


@runtime_checkable
class RemoteBackend(Protocol):
    """The port: submit, poll, fetch, cancel.  ``name`` is the config ``backend`` value."""

    name: str

    def submit(self, request: RemoteRequest) -> RunRef: ...

    def poll(self, ref: RunRef) -> RunStatus: ...

    def fetch(self, ref: RunRef) -> list[RemoteVerdict]: ...

    def cancel(self, ref: RunRef) -> None: ...
