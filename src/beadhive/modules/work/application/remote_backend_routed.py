"""The ``gh-actions`` backend for ONE routing entry (bh-71xzhx; routing ADR D2, D3, D8).

:class:`RoutedGhActionsBackend` is the landed :class:`~.remote_backend_gh.GhActionsBackend`
driven by a ``work.validation_routing`` entry instead of the ``work.validation_remote`` section:

* **Its name is the entry's.**  Every :class:`RunRef` it returns carries the routing entry's
  name in ``backend``, which is what the route ledger keys on and what the trust seam's
  producer cross-check compares (routing ADR D8).  A v1 shard verdict names the backend TYPE
  (``gh-actions``), so a fetched verdict passes the identity check only when the entry is
  named ``gh-actions`` -- the name routing ADR D1's migration gives it.  Any other name fails
  closed: its verdicts are refused, the key's outcome is ``unknown`` and a ``local`` entry
  decides it.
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

import json
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from beadhive.modules.config.contracts import GhActionsRoutingBackend

from ..contracts.remote_backend import (
    RemoteBackendError,
    RemoteRunUnobserved,
    RemoteVerdict,
    RunRef,
)
from ..domain.remote_validation import RemoteRequest
from .remote_backend_gh import (
    DISPATCH_WORKFLOW,
    DISPATCH_WORKFLOW_NAME,
    DispatchLookup,
    GhActionsBackend,
    dispatch_main_with_input,
)
from .remote_push import (
    PHASE2_WRAPPER_SUBJECT,
    WRAPPER_SUBJECT,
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
    ``ref_prefix``, ``problems()``), taken from one routing entry.  ``backend`` is the entry's
    NAME, so the pushed request's :class:`RunRef` names the entry."""

    entry: GhActionsRoutingBackend
    enabled: bool = True

    @property
    def backend(self) -> str:
        return self.entry.name

    @property
    def repository(self) -> str:
        return self.entry.repository

    @property
    def ref_prefix(self) -> str:
        return self.entry.ref_prefix

    def problems(self) -> list[str]:
        return []  # the effective routing section's problems() refuse the gate before this


@dataclass
class RoutedGhActionsBackend(GhActionsBackend):
    """``GhActionsBackend`` for one routing entry (module docstring).  ``config`` is an
    :class:`EntryPushConfig`; ``integration_branch`` is where a phase-2 run is dispatched."""

    integration_branch: str = "main"
    lookup: DispatchLookup = field(default_factory=DispatchLookup)
    sleep: Callable[[float], None] = time.sleep
    #: Per validate ref, per key: why the last :meth:`fetch` refused a verdict (identity).
    _refused: dict[str, dict[str, tuple[str, ...]]] = field(
        default_factory=dict, init=False, repr=False
    )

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
        if not isinstance(request, RemoteRequest):
            raise TypeError("submit takes a RemoteRequest")
        try:
            return self.push(  # type: ignore[call-arg]
                self.config,
                repo=self.repo,
                request=request,
                remote=self.remote,
                runner=self.git,
                clock=self.clock,
                subject=self.wrapper_subject,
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

    def dispatch(self, ref: RunRef, *, corr: str, sign: bool) -> RunRef:
        """Dispatch the phase-2 workflow for ``ref``'s pushed W; return ``ref`` with its run."""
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
                branch=self.integration_branch,
                gh=gh,
                workflow=self.workflow_file,
                workflow_name=self.workflow_name,
                lookup=self.lookup,
                sleep=self.sleep,
            )
        except RemoteBackendError as exc:
            if accepted:  # GitHub took the dispatch: a run may exist that we cannot see
                raise RemoteRunUnobserved(str(exc)) from None
            raise
        return found.run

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


def routed_gh_backend(
    entry: GhActionsRoutingBackend,
    *,
    repo: Path,
    workdir: Path,
    integration_branch: str,
) -> RoutedGhActionsBackend:
    """The production backend for ``entry`` (the composition's one construction seam).

    Every git call is bounded like the advisory lane's (bh-og176l): the default timeouts, with
    the longer one for push and fetch, and a timeout is a failed result, never an exception.
    ``gh`` keeps ``run_gh``'s own default bound."""
    return RoutedGhActionsBackend(
        config=EntryPushConfig(entry),
        repo=repo,
        workdir=workdir,
        git=bounded_git_runner(),
        integration_branch=integration_branch,
    )
