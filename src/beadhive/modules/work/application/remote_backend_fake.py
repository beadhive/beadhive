"""An in-memory :class:`RemoteBackend` for tests (bh-ggzzgt.3): no git, no network, no clock."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from beadhive.modules.config.contracts import VALIDATION_SHADOW_REF_DIR

from ..contracts.remote_backend import (
    Conclusion,
    RemoteBackendError,
    RemoteCancelUnsupported,
    RemoteRunNotComplete,
    RemoteVerdict,
    RunRef,
    RunState,
    RunStatus,
    reconcile_shards,
    unreconciled,
)
from ..domain.remote_validation import (
    LEGACY_REF_PREFIX,
    REF_PREFIX,
    RemoteRequest,
    collect_document,
    collect_text,
    parse_validate_ref,
    run_url,
    validate_ref_name,
    verdict_document,
    verdict_text,
)

__all__ = ["FakeRemoteBackend"]


def _is_validate_ref(ref: str, prefix: str) -> bool:
    """Whether ``ref`` parses as a validate ref (gate or shadow) under ``prefix``."""
    try:
        parse_validate_ref(ref, prefix=prefix)
    except ValueError:
        return False
    return True


def _is_legacy_ref(ref: str) -> bool:
    """Whether ``ref`` is an exact legacy lane name (``<bead>-<12 hex>``, never a shadow ref)."""
    if ref.removeprefix(LEGACY_REF_PREFIX).startswith("shadow/"):
        return False
    return _is_validate_ref(ref, LEGACY_REF_PREFIX)


@dataclass
class _FakeRun:
    request: RemoteRequest
    ref: RunRef
    step: int = 0
    run_id: int | None = None
    attempt: int = 1
    cancelled: bool = False


#: The fake's progression, one entry per :meth:`FakeRemoteBackend.advance`.
_FAKE_STEPS: tuple[tuple[RunState, bool], ...] = (
    ("queued", False),  # pushed, no run visible yet
    ("queued", True),  # the run exists, waiting for a runner
    ("running", True),
    ("completed", True),
)

_PASSING_JUNIT = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<testsuites><testsuite name="pytest" tests="1">'
    '<testcase classname="fake" name="{label}"/>'
    "</testsuite></testsuites>\n"
)
_FAILING_JUNIT = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<testsuites><testsuite name="pytest" tests="1">'
    '<testcase classname="fake" name="{label}"><failure message="planted failure"/></testcase>'
    "</testsuite></testsuites>\n"
)


@dataclass
class FakeRemoteBackend:
    """An in-memory ``RemoteBackend``: no git, no network, no clock.

    ``submit`` derives a deterministic wrapper head sha W from the request; the run then
    advances only when a test calls :meth:`advance` (queued without a run -> queued with a run
    -> running -> completed), and :meth:`rerun` starts the next attempt of a completed run.
    ``fetch`` writes each shard's verdict JSON and JUnit report (one test per shard) and each
    sharded key's collect document under ``workdir`` (built with
    :func:`~beadhive.modules.work.domain.remote_validation.verdict_document` and
    ``collect_document``, the builders the runner uses, from a checkout that measured C's commit
    and tree), reconciles every sharded key (``reconcile_shards``) and returns the verdicts,
    those of a key that did not reconcile as ``unreconciled``.

    Scripting: ``failing`` names shard labels (``stateful-2-of-4``) whose key fails;
    ``missing`` names labels whose artifacts never appear (a collect's label is
    ``stateful-of-4``); ``dropped`` names sharded keys whose collect job selected one test more
    than the shards ran (a test no shard ran); ``conclusion`` overrides the completed run's
    conclusion (default: ``failure`` if any job fails or is missing, else ``success`` -- every
    job of a ``dropped`` key is green).

    ``cancel`` stops an open run: its next poll is ``completed`` with conclusion ``cancelled``
    and its ``fetch`` returns no verdict (no job uploaded one before it stopped).  Cancelling a
    completed or already-cancelled run is a no-op; :attr:`cancels` counts the calls that
    stopped a run.  With ``can_cancel`` false the fake behaves like a backend that cannot
    cancel (:class:`RemoteCancelUnsupported`).
    """

    workdir: Path
    repository: str = "example/example"
    name: str = "gh-actions"
    #: The validate-ref base (``work.validation_remote.ref_base``): every submit, force-update
    #: and prune stays under it.  ``ref_prefix`` defaults to it; one outside it is refused.
    ref_base: str = REF_PREFIX
    ref_prefix: str = ""
    failing: frozenset[str] = frozenset()
    missing: frozenset[str] = frozenset()
    dropped: frozenset[str] = frozenset()
    conclusion: Conclusion | None = None
    can_cancel: bool = True
    cancels: int = field(default=0, init=False)
    #: The fake remote's refs and their tip times: every submit adds its validate ref; a test
    #: seeds others (``refs/heads/main``, ...) to prove ``prune`` never reaches outside the prefix.
    remote_refs: dict[str, datetime] = field(default_factory=dict)
    #: ``prune``'s age cutoff and clock (a test sets them; no real time is read).
    prune_after: timedelta = timedelta(days=7)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    prune_calls: int = field(default=0, init=False)
    legacy_sweeps: int = field(default=0, init=False)
    prune_error: str = ""
    _runs: dict[str, _FakeRun] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.ref_prefix:
            self.ref_prefix = self.ref_base
        if not self.ref_prefix.startswith(self.ref_base) or not self.ref_prefix.endswith("/"):
            raise ValueError(
                f"ref_prefix must be the ref_base {self.ref_base} or a sub-prefix of it: "
                f"{self.ref_prefix!r}"
            )

    # -- the port ---------------------------------------------------------------------------

    def submit(self, request: RemoteRequest) -> RunRef:
        return self._submit(request, self.ref_prefix)

    def submit_shadow(self, request: RemoteRequest) -> RunRef:
        """``submit`` for an advisory shadow: its ref is under ``<ref_prefix>shadow/``, as the
        routed gh-actions backend's is, so it never shares a ref with a gate request."""
        return self._submit(request, self.ref_prefix + VALIDATION_SHADOW_REF_DIR)

    def _submit(self, request: RemoteRequest, prefix: str) -> RunRef:
        if not isinstance(request, RemoteRequest):
            raise TypeError("submit takes a RemoteRequest")
        head = hashlib.sha1(
            json.dumps(request.to_json(), sort_keys=True).encode(), usedforsecurity=False
        ).hexdigest()
        ref = RunRef(
            backend=self.name,
            repository=self.repository,
            ref=validate_ref_name(request.bead, request.commit, prefix=prefix, base=self.ref_base),
            head_sha=head,
            commit=request.commit,
            tree=request.tree,
            bead=request.bead,
        )
        # A resubmit of the same request is the same ref: it restarts the run (force-push).
        self._runs[ref.ref] = _FakeRun(request=request, ref=ref)
        self.remote_refs[ref.ref] = self.clock()
        return ref

    def prune(self, *, legacy: bool = False) -> list[str]:
        """Delete the fake remote's expired refs under ``ref_prefix`` and nothing else (the same
        confinement as ``remote_push.prune_validate_refs``); return them, sorted.  ``legacy``
        also deletes every ``<bead>-<12 hex>`` ref directly under the legacy base, as
        ``remote_push.sweep_legacy_refs`` does (the fake has no commit subjects to check)."""
        self.prune_calls += 1
        self.legacy_sweeps += int(legacy)
        if self.prune_error:
            raise RemoteBackendError(self.prune_error)
        cutoff = self.clock() - self.prune_after
        gone = sorted(
            ref
            for ref, tip in self.remote_refs.items()
            if (tip < cutoff and _is_validate_ref(ref, self.ref_prefix))
            or (legacy and self.ref_base != LEGACY_REF_PREFIX and _is_legacy_ref(ref))
        )
        for ref in gone:
            del self.remote_refs[ref]
        return gone

    def poll(self, ref: RunRef) -> RunStatus:
        run = self._run(ref)
        state, _ = _FAKE_STEPS[run.step]
        current = run.ref if run.run_id is None else run.ref.with_run(run.run_id, run.attempt)
        conclusion = self._conclusion(run) if state == "completed" else None
        return RunStatus(state=state, run=current, conclusion=conclusion)

    def fetch(self, ref: RunRef) -> list[RemoteVerdict]:
        run = self._run(ref)
        if _FAKE_STEPS[run.step][0] != "completed":
            raise RemoteRunNotComplete(f"run for {ref.ref} has not completed")
        assert run.run_id is not None
        if run.cancelled:
            return []
        out = []
        for shard in run.request.shards():
            if shard.label in self.missing:
                continue
            folder = self.workdir / str(run.run_id)
            junit_dir = folder / shard.sibling("junit").name
            junit_dir.mkdir(parents=True, exist_ok=True)
            report = junit_dir / f"pytest-fake-{shard.index}.xml"
            failing = shard.label in self.failing
            template = _FAILING_JUNIT if failing else _PASSING_JUNIT
            report.write_text(template.format(label=shard.label), encoding="utf-8")
            verdict = verdict_document(
                run.request,
                shard,
                tree=run.request.tree,
                sha=run.request.commit,
                backend=self.name,
                run_url=self._url(run),
                run_attempt=run.attempt,
                job_url=f"{self._url(run)}/job/{shard.index}",
                wall_seconds=1.0,
                exit_code=1 if failing else 0,
                junit=[report.name],
                # The fake writes the report, so it knows the tally a JUnit summary would give.
                counts={
                    "passed": 0 if failing else 1,
                    "failed": int(failing),
                    "skipped": 0,
                    "errors": 0,
                },
            )
            verdict_dir = folder / shard.name
            verdict_dir.mkdir(parents=True, exist_ok=True)
            (verdict_dir / shard.verdict_file).write_text(verdict_text(verdict), encoding="utf-8")
            out.append(RemoteVerdict(shard=shard, verdict=verdict, junit_paths=(report,)))
        for item in run.request.keys:
            if item.shards == 1:
                continue
            collect = next(c for c in run.request.collects() if c.key == item.key)
            document = None
            if collect.label not in self.missing:
                document = collect_document(
                    run.request,
                    collect,
                    tree=run.request.tree,
                    sha=run.request.commit,
                    backend=self.name,
                    run_url=self._url(run),
                    run_attempt=run.attempt,
                    selected=item.shards + (item.key in self.dropped),
                )
                folder = self.workdir / str(run.run_id) / collect.name
                folder.mkdir(parents=True, exist_ok=True)
                (folder / collect.collect_file).write_text(collect_text(document), encoding="utf-8")
            problems = reconcile_shards(
                run.ref.with_run(run.run_id, run.attempt), item, document, out
            )
            if problems:
                out = [unreconciled(v, problems) if v.shard.key == item.key else v for v in out]
        return out

    def cancel(self, ref: RunRef) -> None:
        run = self._run(ref)
        if not self.can_cancel:
            raise RemoteCancelUnsupported(f"{self.name} (fake) cannot cancel; abandon the run")
        if _FAKE_STEPS[run.step][0] == "completed":
            return  # idempotent: a completed (or already cancelled) run is left as it is
        if run.run_id is None:
            run.run_id = self._next_run_id()
        run.cancelled = True
        run.step = len(_FAKE_STEPS) - 1
        self.cancels += 1

    # -- test controls ----------------------------------------------------------------------

    def advance(self, ref: RunRef) -> None:
        """Move the run one step forward (a no-op once completed)."""
        run = self._run(ref)
        if run.step < len(_FAKE_STEPS) - 1:
            run.step += 1
        if _FAKE_STEPS[run.step][1] and run.run_id is None:
            run.run_id = self._next_run_id()

    def rerun(self, ref: RunRef) -> None:
        """Start the next attempt of a completed run: same run id and URL, attempt + 1."""
        run = self._run(ref)
        if _FAKE_STEPS[run.step][0] != "completed":
            raise RemoteBackendError(f"run for {ref.ref} has not completed; cannot re-run")
        run.attempt += 1
        run.cancelled = False
        run.step = 1  # the run exists again, waiting for a runner

    def complete(self, ref: RunRef) -> None:
        """Advance the run straight to completed."""
        while self.poll(ref).state != "completed":
            self.advance(ref)

    # -- internals --------------------------------------------------------------------------

    def _run(self, ref: RunRef) -> _FakeRun:
        run = self._runs.get(ref.ref)
        if run is None or not run.ref.same_request(ref):
            raise RemoteBackendError(f"no run submitted for {ref.ref} at {ref.head_sha[:12]}")
        return run

    def _next_run_id(self) -> int:
        return 1000 + len([r for r in self._runs.values() if r.run_id is not None])

    def _url(self, run: _FakeRun) -> str:
        assert run.run_id is not None
        return run_url(self.repository, run.run_id)

    def _conclusion(self, run: _FakeRun) -> Conclusion:
        if run.cancelled:
            return "cancelled"
        if self.conclusion is not None:
            return self.conclusion
        labels = {item.label for item in (*run.request.shards(), *run.request.collects())}
        return "failure" if labels & (self.failing | self.missing) else "success"
