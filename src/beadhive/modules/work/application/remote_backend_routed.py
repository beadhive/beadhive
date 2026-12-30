"""The ``gh-actions`` backend for ONE routing entry (bh-71xzhx; routing ADR D2, D3, D8).

:class:`RoutedGhActionsBackend` is the landed :class:`~.remote_backend_gh.GhActionsBackend`
driven by a ``work.validation_routing`` entry instead of the ``work.validation_remote`` section:

* **Its name is the entry's.**  Every :class:`RunRef` it returns carries the routing entry's
  name in ``backend``, which is what the route ledger keys on and what the trust seam's
  producer cross-check compares (routing ADR D8).  The phase-2 workflow writes every shard
  verdict and collect document with ``--backend <entry name>`` (bh-gbbdbz), so a fetched
  verdict of any entry name passes the identity check.  The phase-1 workflow (``validate.yml``)
  still names the backend TYPE (``gh-actions``): a ``candidate-ref`` entry of any other name
  fails closed there (its verdicts are refused, the key's outcome is ``unknown`` and a
  ``local`` entry decides it).
* **Gate and shadow refs are apart.**  A gate request is pushed under the entry's
  ``ref_prefix``; an advisory shadow (:meth:`submit_shadow`) under ``<ref_prefix>shadow/``, and
  its phase-2 dispatch says ``purpose=shadow``, which keys the workflow's concurrency group.  A
  gate run and a shadow of one candidate never overwrite or cancel each other (bh-gbbdbz).
* **``dispatch: candidate-ref``** (phase 1) is the landed push-triggered lane, unchanged: push
  the wrapper W, find the ``push`` run of the entry's ``workflow_name`` on the validate ref.
* **``dispatch: main-with-input``** (phase 2) pushes W with :data:`PHASE2_WRAPPER_SUBJECT`
  (``[skip ci]``: the push starts no ``on: push`` workflow, so the phase-1 ``validate``
  workflow does not ALSO run the request -- review carry-over (a)), then :meth:`dispatch` runs
  the phase-2 workflow on the integration branch through the landed
  :func:`~.remote_backend_gh.dispatch_main_with_input` and pins the run id it finds; a dispatch
  GitHub accepted whose run is then not found or not verified is ``RemoteRunUnobserved`` (a
  post-execution 75 for the router, never a retry elsewhere).  Polling and
  fetching then accept only that ``workflow_dispatch`` run on the integration branch.
  A run found while still in GitHub's queue (its title still the workflow's name, bh-1ny163)
  is returned at once and waited on; each :meth:`poll` then proves its title before the run
  counts as observed (a run that starts under another title is ``RemoteRunUnobserved``: a
  foreign run, never waited on).  A run that has started but still shows the workflow's name
  is given :attr:`title_grace_s` (the dispatch read's own window, on the injected ``clock``)
  to show its title before it is refused the same way (bh-8bqi9a).  :meth:`expect_dispatched`
  arms the same proof for a run a later process re-observes by its id.
  A dispatch whose run was never observed is looked up once more by its correlation id
  (:meth:`find_dispatched`) when the route ledger's reclaim pass reaches it after
  :attr:`dispatch_window_s`; a run not found then is retired from the ledger.
  :meth:`signed_material` downloads the run's ``attestation`` artifact (the parsed
  ``attestation-<key>.json`` and the ``attestation.sigstore.jsonl`` bundle path) for the trust
  seam.  A main-with-input entry that leaves ``workflow`` / ``workflow_name`` at the phase-1
  defaults uses the phase-2 workflow (``validate-dispatch.yml`` / ``validate-dispatch``).
* **Health** (:meth:`probe`) is local only: ``gh`` on ``PATH``; a ``token_ref`` is reported
  unhealthy (value-free) because fnox resolution for routed entries is not wired yet, so the
  router moves on to the next entry.  Workflow registration is the doctor's report.

``gh`` and ``git`` are injected exactly as for the parent class; nothing here reads a token.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from beadhive.modules.config.contracts import (
    VALIDATION_SHADOW_REF_DIR,
    GhActionsRoutingBackend,
)

from ..contracts.remote_backend import (
    RemoteBackendError,
    RemoteRunUnobserved,
    RemoteVerdict,
    RunRef,
    RunStatus,
)
from ..domain.remote_validation import RemoteRequest
from . import remote_push
from .remote_backend_gh import (
    _NOTHING_TO_DOWNLOAD,
    DISPATCH_RUN_FIELDS,
    DISPATCH_RUN_NAME,
    DISPATCH_WORKFLOW,
    DISPATCH_WORKFLOW_NAME,
    DispatchLookup,
    GhActionsBackend,
    GhResult,
    SeedPins,
    _printed_run_id,
    dispatch_command,
    dispatch_main_with_input,
    find_dispatched_run,
    is_dispatched_run,
    is_queued_dispatch,
    is_running_unnamed_dispatch,
    observed_fields,
    run_gh,
)
from .remote_push import (
    PHASE2_WRAPPER_SUBJECT,
    WRAPPER_SUBJECT,
    GitResult,
    RemotePushError,
    bounded_git_runner,
    redact,
)

__all__ = [
    "ATTESTATION_ARTIFACT",
    "BUNDLE_FILE",
    "EntryPushConfig",
    "RoutedGhActionsBackend",
    "routed_gh_backend",
]

#: The phase-2 workflow's signed artifact and the bundle file in it (validate-dispatch.yml).
ATTESTATION_ARTIFACT = "attestation"
BUNDLE_FILE = "attestation.sigstore.jsonl"
#: The phase-1 defaults of a gh-actions routing entry (routing ADR D3).
_PHASE1_WORKFLOW = ".github/workflows/validate.yml"
_PHASE1_WORKFLOW_NAME = "validate"


@dataclass(frozen=True)
class EntryPushConfig:
    """The section shape ``remote_push`` reads (``enabled``, ``backend``, ``repository``,
    ``ref_base``, ``ref_prefix``, ``problems()``), taken from one routing entry.  ``backend`` is
    the entry's NAME, so the pushed request's :class:`RunRef` names the entry.  ``purpose``
    picks the ref namespace: the entry's ``ref_prefix`` for a ``gate`` request,
    ``<ref_prefix>shadow/`` for a ``shadow`` one."""

    entry: GhActionsRoutingBackend
    enabled: bool = True
    purpose: str = "gate"

    @property
    def backend(self) -> str:
        return self.entry.name

    @property
    def repository(self) -> str:
        return self.entry.repository

    @property
    def ref_base(self) -> str:
        """The entry's validate-ref base: a shadow's ``<ref_prefix>shadow/`` stays under it."""
        return self.entry.ref_base

    @property
    def ref_prefix(self) -> str:
        if self.purpose == "shadow":
            return self.entry.ref_prefix + VALIDATION_SHADOW_REF_DIR
        return self.entry.ref_prefix

    @property
    def prune_after_days(self) -> int:
        return self.entry.prune_after_days

    @property
    def prune_interval_hours(self) -> int:
        return self.entry.prune_interval_hours

    def problems(self, *, integration_branch: str = "main") -> list[str]:
        """The entry's validate-ref namespace problems (bh-am7yv4).  The effective routing
        section's ``problems()`` refuse the gate with the hive's own integration branch before
        this; it is re-checked here so no push or prune runs under a namespace that is not."""
        return self.entry.ref_namespace_problems(integration_branch=integration_branch)


@dataclass
class RoutedGhActionsBackend(GhActionsBackend):
    """``GhActionsBackend`` for one routing entry (module docstring).  ``config`` is an
    :class:`EntryPushConfig`; ``integration_branch`` is where a phase-2 run is dispatched."""

    integration_branch: str = "main"
    lookup: DispatchLookup = field(default_factory=DispatchLookup)
    sleep: Callable[[float], None] = time.sleep
    #: How long past the dispatch's own lookup (``lookup.attempts`` x ``lookup.delay``) a run
    #: GitHub accepted may still be missing from ``gh run list`` before reclaim retires it.
    dispatch_grace_s: float = 600.0
    #: Per validate ref, per key: why the last :meth:`fetch` refused a verdict (identity).
    _refused: dict[str, dict[str, tuple[str, ...]]] = field(
        default_factory=dict, init=False, repr=False
    )
    #: Run id -> the title it must show once it starts: a run found still queued, whose title
    #: is not proven yet (bh-1ny163).  :meth:`poll` proves it, or refuses the run.
    _unconfirmed: dict[int, str] = field(default_factory=dict, init=False, repr=False)
    #: Run id -> when (``clock``) a poll first saw it started under the workflow's name, the
    #: start of its :attr:`title_grace_s` (bh-8bqi9a).
    _unnamed_since: dict[int, datetime] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        entry = getattr(self.config, "entry", None)
        if not isinstance(entry, GhActionsRoutingBackend):
            raise ValueError(
                "RoutedGhActionsBackend needs an EntryPushConfig of a gh-actions entry"
            )
        self.name = entry.name
        self.workflow = self.workflow_name

    @property
    def entry(self) -> GhActionsRoutingBackend:
        return self.config.entry  # type: ignore[attr-defined, no-any-return]

    @property
    def dispatched(self) -> bool:
        """Whether this entry runs the phase-2 workflow (``dispatch: main-with-input``)."""
        return self.entry.dispatch == "main-with-input"

    @property
    def workflow_file(self) -> str:
        if self.dispatched and self.entry.workflow == _PHASE1_WORKFLOW:
            return DISPATCH_WORKFLOW
        return self.entry.workflow

    @property
    def workflow_name(self) -> str:
        if self.dispatched and self.entry.workflow_name == _PHASE1_WORKFLOW_NAME:
            return DISPATCH_WORKFLOW_NAME
        return self.entry.workflow_name

    @property
    def wrapper_subject(self) -> str:
        """W's message: ``[skip ci]`` for a phase-2 request (review carry-over (a))."""
        return PHASE2_WRAPPER_SUBJECT if self.dispatched else WRAPPER_SUBJECT

    # -- the port --------------------------------------------------------------------------

    def submit(self, request: RemoteRequest) -> RunRef:
        """Push a GATE request's W under the entry's ``ref_prefix``."""
        return self._submit(request, "gate")

    def submit_shadow(self, request: RemoteRequest) -> RunRef:
        """Push an advisory SHADOW request's W under ``<ref_prefix>shadow/``, so it never moves
        or deletes the validate ref of a gate request of the same candidate."""
        return self._submit(request, "shadow")

    def _purpose_config(self, purpose: str) -> EntryPushConfig:
        return EntryPushConfig(self.entry, enabled=self.config.enabled, purpose=purpose)

    def _submit(self, request: RemoteRequest, purpose: str) -> RunRef:
        if not isinstance(request, RemoteRequest):
            raise TypeError("submit takes a RemoteRequest")
        try:
            return self.push(  # type: ignore[call-arg]
                self._purpose_config(purpose),
                repo=self.repo,
                request=request,
                remote=self.remote,
                runner=self.git,
                clock=self.clock,
                subject=self.wrapper_subject,
            )
        except RemotePushError as exc:
            raise RemoteBackendError(str(exc)) from None

    def delete(self, ref: RunRef) -> None:
        """Delete ``ref``'s validate ref, under the namespace its purpose was pushed to."""
        shadow = self._purpose_config("shadow")
        purpose = "shadow" if ref.ref.startswith(shadow.ref_prefix) else "gate"
        self._check(ref)
        try:
            remote_push.delete_validate_ref(
                self._purpose_config(purpose),
                repo=self.repo,
                ref=ref.ref,
                remote=self.remote,
                runner=self.git,
            )
        except RemotePushError as exc:
            raise RemoteBackendError(str(exc)) from None

    def fetch(self, ref: RunRef) -> list[RemoteVerdict]:
        """The landed ``fetch``; what it refused is kept for :meth:`refusals`."""
        fetched = self._fetch(ref)
        by_key: dict[str, tuple[str, ...]] = {}
        for name, reasons in sorted(fetched.refused.items()):
            by_key[name.key] = (*by_key.get(name.key, ()), *reasons)
        self._refused[ref.ref] = by_key
        return fetched.verdicts

    def refusals(self, ref: RunRef, key: str) -> tuple[str, ...]:
        """Why the last :meth:`fetch` of ``ref`` refused ``key``'s verdicts (a verdict whose
        identity is not this run's, say), so the router names that instead of the missing
        shard it leaves; empty when nothing was refused."""
        return self._refused.get(ref.ref, {}).get(key, ())

    # -- phase 2 ---------------------------------------------------------------------------

    def dispatch(
        self,
        ref: RunRef,
        *,
        corr: str,
        sign: bool,
        purpose: str = "gate",
        seed: SeedPins | None = None,
    ) -> RunRef:
        """Dispatch the phase-2 workflow for ``ref``'s pushed W; return ``ref`` with its run.

        ``purpose`` is the request's (``gate`` or ``shadow``): it keys the run's concurrency
        group, so a shadow never cancels a gate run of the same bead, nor the reverse.
        ``seed`` is the trust entry's seed pins, when it has them (``dispatch_inputs``)."""
        if not self.dispatched:
            raise RemoteBackendError(f"{self.name} is not a main-with-input entry")
        accepted: list[bool] = []

        def gh(args):
            result = self.gh(args)
            if list(args[:2]) == ["workflow", "run"] and result.returncode == 0:
                accepted.append(True)
            return result

        try:
            found = dispatch_main_with_input(
                ref,
                corr=corr,
                backend=self.name,
                sign=sign,
                purpose=purpose,
                seed=seed,
                branch=self.integration_branch,
                gh=gh,
                workflow=self.workflow_file,
                workflow_name=self.workflow_name,
                lookup=self.lookup,
                sleep=self.sleep,
                queued_ok=True,
            )
        except RemoteBackendError as exc:
            if accepted:  # GitHub took the dispatch: a run may exist that we cannot see
                raise RemoteRunUnobserved(str(exc)) from None
            raise
        if found.queued:
            assert found.run.run_id is not None
            self.expect_dispatched(found.run.run_id, corr)
        return found.run

    def dispatch_only(
        self,
        ref: RunRef,
        *,
        corr: str,
        sign: bool,
        purpose: str = "gate",
        seed: SeedPins | None = None,
    ) -> RunRef:
        """:meth:`dispatch` without looking for the run: ONE ``gh workflow run``, and ``ref``
        with the run whose URL it printed, queued or not (a queued run does not show its title
        yet, so no lookup by ``corr`` finds it, bh-1ny163).  A call that timed out may have
        been accepted, so it counts as sent: ``ref`` comes back with no run id, a later pass
        looks for it by ``corr`` (:meth:`find_dispatched`), and one GitHub never took is
        retired after its dispatch window."""
        if not self.dispatched:
            raise RemoteBackendError(f"{self.name} is not a main-with-input entry")
        args = dispatch_command(
            ref,
            corr=corr,
            backend=self.name,
            sign=sign,
            purpose=purpose,
            seed=seed,
            branch=self.integration_branch,
            workflow=self.workflow_file,
        )
        result = self.gh(args)
        if result.returncode not in (0, 124):
            raise RemoteBackendError(
                f"gh workflow run failed ({result.returncode}): "
                f"{redact((result.stderr or result.stdout).strip())[:500]}"
            )
        run_id = _printed_run_id(result.stdout + "\n" + result.stderr, ref.repository)
        return ref if run_id is None else ref.with_run(run_id, 1)

    def expect_dispatched(self, run_id: int, corr: str) -> None:
        """Prove run ``run_id``'s title (``bh-validate <corr>``) at each :meth:`poll` until it
        shows it (bh-1ny163): a run found still queued, or one a later process re-observes."""
        self._unconfirmed[run_id] = DISPATCH_RUN_NAME.format(corr=corr)

    @property
    def title_grace_s(self) -> float:
        """How long a run that has started may still show the workflow's name before it is
        refused (bh-8bqi9a): the window the post-dispatch read gives a run to show its title
        (``dispatch_lookup_attempts`` x ``dispatch_lookup_delay_seconds``, 2 min by default)."""
        return max(self.lookup.attempts, 1) * self.lookup.delay

    def poll(self, ref: RunRef) -> RunStatus:
        """The landed ``poll``, except for a run whose title is not proven yet: while it is still
        in GitHub's queue under the workflow's name it is ``queued``; once it shows its own
        title it is proven and polled as any other.  A run that has started (not completed)
        under the workflow's name is polled as running for :attr:`title_grace_s` from the poll
        that first saw it so, on the injected ``clock`` (bh-8bqi9a); past it, as for any other
        title or a completed run under the workflow's name, it is :class:`RemoteRunUnobserved`
        (a foreign run, never ours)."""
        title = self._unconfirmed.get(ref.run_id) if ref.run_id is not None else None
        if title is None or not self.dispatched:
            return super().poll(ref)
        self._check(ref)
        assert ref.run_id is not None
        fields = ",".join((*DISPATCH_RUN_FIELDS, "jobs"))
        view = self._gh_json(
            ["run", "view", str(ref.run_id), "-R", ref.repository, "--json", fields]
        )
        branch = self.integration_branch
        name = self.workflow_name
        if is_dispatched_run(
            view, run_id=ref.run_id, title=title, branch=branch, workflow_name=name
        ):
            assert isinstance(view, dict)
            del self._unconfirmed[ref.run_id]
            self._unnamed_since.pop(ref.run_id, None)
            return self._status(ref, view)
        if is_queued_dispatch(
            view, run_id=ref.run_id, branch=branch, workflow_name=self.workflow_name
        ):
            return RunStatus(state="queued", run=ref)
        why = ""
        if is_running_unnamed_dispatch(view, run_id=ref.run_id, branch=branch, workflow_name=name):
            assert isinstance(view, dict)
            now = self.clock()
            since = self._unnamed_since.setdefault(ref.run_id, now)
            waited = (now - since).total_seconds()
            if waited < self.title_grace_s:
                return self._status(ref, view)
            why = f" {waited:.0f}s after it started (title grace {self.title_grace_s:.0f}s)"
        self._unnamed_since.pop(ref.run_id, None)
        raise RemoteRunUnobserved(
            f"run {ref.run_id} refused, {observed_fields(view)}{why}; not the "
            f"{self.workflow_name} workflow_dispatch run {title!r} on {branch}"
        )

    @property
    def dispatch_window_s(self) -> float:
        """How long after its ledger entry was opened a dispatched run may still be unobserved:
        the dispatch's own lookup window plus :attr:`dispatch_grace_s`."""
        return max(self.lookup.attempts, 1) * self.lookup.delay + self.dispatch_grace_s

    def find_dispatched(self, ref: RunRef, *, corr: str) -> RunRef | None:
        """``ref`` with the run dispatched for ``corr``, or ``None`` when no such run exists.

        ONE ``gh run list`` (:func:`~.remote_backend_gh.find_dispatched_run`): the phase-2
        workflow's ``workflow_dispatch`` run on the integration branch named for ``corr``, with
        its id and attempt.  Raises :class:`RemoteBackendError` when gh fails or two runs carry
        the name; ``None`` for an entry that does not dispatch."""
        if not self.dispatched:
            return None
        self._check(ref)
        run = find_dispatched_run(
            self.gh,
            ref.repository,
            title=DISPATCH_RUN_NAME.format(corr=corr),
            branch=self.integration_branch,
            workflow=self.workflow_file,
            workflow_name=self.workflow_name,
        )
        if run is None:
            return None
        return ref.with_run(run["databaseId"], run["attempt"])

    def _ours(self, ref: RunRef, run: object) -> bool:
        if not self.dispatched:
            return super()._ours(ref, run)
        return (
            isinstance(run, dict)
            and type(run.get("databaseId")) is int
            and run["databaseId"] == ref.run_id
            and run.get("event") == "workflow_dispatch"
            and run.get("headBranch") == self.integration_branch.removeprefix("refs/heads/")
            and run.get("workflowName") == self.workflow_name
        )

    def _find(self, ref: RunRef) -> dict | None:
        if self.dispatched:
            return None  # the run id comes from the dispatch, never from a branch lookup
        return super()._find(ref)

    def signed_material(self, ref: RunRef, key: str) -> tuple[Mapping | None, Path | None]:
        """The run's parsed ``attestation-<key>.json`` and the bundle path, or ``(None, None)``
        (no such artifact, an unsigned run, any download or parse failure)."""
        if ref.run_id is None:
            return None, None
        self.workdir.mkdir(parents=True, exist_ok=True)
        folder = Path(
            tempfile.mkdtemp(prefix=f"attest-{ref.run_id}-{ref.run_attempt}-", dir=self.workdir)
        )
        result = self.gh(
            [
                "run",
                "download",
                str(ref.run_id),
                "-R",
                ref.repository,
                "-D",
                str(folder),
                "-n",
                ATTESTATION_ARTIFACT,
            ]
        )
        if result.returncode != 0:
            said = (result.stderr + result.stdout).lower()
            if any(text in said for text in _NOTHING_TO_DOWNLOAD):
                return None, None
            detail = redact((result.stderr or result.stdout).strip())[:200]
            raise RemoteBackendError(f"gh run download attestation failed: {detail}")
        try:
            document = json.loads((folder / f"attestation-{key}.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None, None
        if not isinstance(document, dict):
            return None, None
        bundle = folder / BUNDLE_FILE
        return document, bundle if bundle.is_file() else None

    # -- health ----------------------------------------------------------------------------

    def probe(self) -> str | None:
        """``None`` when healthy, else a value-free reason (module docstring)."""
        if self.entry.token_ref is not None:
            return "token_ref (fnox) resolution is not wired for routed entries yet"
        if shutil.which("gh") is None:
            return "gh is not installed on this host"
        return None


#: The one deadline every ``git`` and ``gh`` call of a send-ahead shares (trust ADR Amendment
#: PE.4): ``(deadline, clock)``; ``None`` outside one, where each call has its entry's bound.
_DEADLINE: ContextVar[tuple[float, Callable[[], float]] | None] = ContextVar(
    "bh_remote_deadline", default=None
)
#: The exit of a call never started because the deadline had passed.
NOT_STARTED = 125


@contextlib.contextmanager
def time_budget(seconds: float, clock: Callable[[], float] = time.monotonic) -> Iterator[None]:
    """The routed backends' ``git`` and ``gh`` calls inside share ``seconds``: each is bounded
    by what is left, and none starts once it is spent."""
    token = _DEADLINE.set((clock() + seconds, clock))
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def budget_left() -> float | None:
    """Seconds left of the enclosing :func:`time_budget`; ``None`` outside one."""
    found = _DEADLINE.get()
    return None if found is None else max(found[0] - found[1](), 0.0)


def bounded_gh(timeout: float, run: Callable[..., GhResult] = run_gh):
    def gh(args):
        left = budget_left()
        if left is None:
            return run(args, timeout=timeout)
        if left <= 0:
            return GhResult(NOT_STARTED, "", "not started: the send's time is spent")
        return run(args, timeout=min(timeout, left))

    return gh


def bounded_git(git_timeout: float, push_timeout: float, make=bounded_git_runner):
    usual = make(git_timeout, push_timeout)

    def git(args, **kwargs):
        left = budget_left()
        if left is None:
            return usual(args, **kwargs)
        if left <= 0:
            return GitResult(NOT_STARTED, "", "not started: the send's time is spent")
        return make(min(git_timeout, left), min(push_timeout, left))(args, **kwargs)

    return git


def routed_gh_backend(
    entry: GhActionsRoutingBackend,
    *,
    repo: Path,
    workdir: Path,
    integration_branch: str,
) -> RoutedGhActionsBackend:
    """The production backend for ``entry`` (the composition's one construction seam).

    Every git call is bounded like the advisory lane's (bh-og176l) by the entry's own
    ``git_timeout_seconds`` / ``push_timeout_seconds`` (push and fetch take the longer one), and
    each ``gh`` call by ``gh_timeout_seconds``; a timeout is a failed result, never an
    exception."""
    gh_timeout = float(entry.gh_timeout_seconds)
    return RoutedGhActionsBackend(
        config=EntryPushConfig(entry),
        repo=repo,
        workdir=workdir,
        git=bounded_git(float(entry.git_timeout_seconds), float(entry.push_timeout_seconds)),
        gh=bounded_gh(gh_timeout),
        integration_branch=integration_branch,
        lookup=DispatchLookup(
            attempts=entry.dispatch_lookup_attempts, delay=entry.dispatch_lookup_delay_seconds
        ),
    )
