"""The ``gh-actions`` :class:`RemoteBackend` (bh-ggzzgt.5): push, find the run, poll, fetch.

It implements the port ``beadhive.modules.work.contracts.remote_backend`` against GitHub Actions
and the ``validate`` workflow (``.github/workflows/validate.yml``, bh-d0q7vs), following bh-dv4eo's
recommendation as adopted by the planner's spec decision on bh-ggzzgt.5:

* :meth:`GhActionsBackend.submit` pushes the wrapper commit W (the request file on top of the
  candidate C) to the validate ref through bh-ggzzgt.4's ``remote_push.push_request``, the half
  of ``push_validate_ref`` that takes an already-built request.  No run exists yet.
* :meth:`GhActionsBackend.poll` finds the run by ``(repository, branch = ref minus refs/heads/,
  head sha W, event push, workflow name)`` with ``gh run list --branch --commit --event push``
  and keeps only runs whose JSON names exactly that branch, sha, event and workflow.  Once found,
  the run id is pinned (``RunRef.with_run``) and ``gh run view <id> --json ...,jobs`` is used
  thereafter.  A run not visible yet is ``queued``, and so is a visible run none of whose jobs
  has started; GitHub's own run status drops back to ``queued`` between jobs, so the state is
  derived from the jobs as well and only ever moves forward.  ``poll`` never sleeps:
  :func:`wait_for_run` owns the wait, with backoff on an INJECTED clock and sleeper and bounded
  deadlines.
* :meth:`GhActionsBackend.fetch` returns what the port promises: for a completed run it first
  checks the wrapper (``remote_push.verify_wrapper``: W's only parent is C and W adds only the
  request file), then downloads the ``verdict-*`` and ``collect-*`` artifacts, refuses every
  verdict whose identity (``verdict_identity_problem``) or artifact name (the JSON's key and
  shard must be the artifact's) is wrong, downloads ``junit-<label>`` only for the verdicts that
  name JUnit reports (the advisory store cross-checks their counts; extra files such as
  ``key.log`` are ignored), and reconciles every sharded key (``reconcile_shards`` /
  ``unreconciled``).  A shard with no acceptable verdict is absent.
* :meth:`GhActionsBackend.results` is what a caller ingests: exactly one verdict per requested
  shard.  An absent shard (no artifact, a refused verdict, a job that died first) becomes an
  ``error`` verdict naming its key, shard, job and why; a ``pass`` whose job did not succeed is
  forced to ``error``; a verdict the store would refuse (its JUnit reports missing or
  disagreeing) becomes an ``error`` verdict (a genuine ``fail`` keeps ``fail``).  Nothing is
  dropped silently.  :func:`ingest` stores them through the store function the caller passes --
  ``validation_records.ingest_advisory`` bound to a hive -- so every record stays ADVISORY and
  never satisfies a gate.

``gh`` and ``git`` are reached only through injectable runners (tests replay recorded API
fixtures; nothing here touches the network in a test) and time only through injected clocks.
Auth is whatever ``gh`` and ``git`` already have: this never reads, stores or prints a token,
and every gh or git message it surfaces passes through ``remote_push.redact``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from ..contracts.remote_backend import (
    Conclusion,
    RemoteBackend,
    RemoteBackendError,
    RemoteRunNotComplete,
    RemoteVerdict,
    RunRef,
    RunState,
    RunStatus,
    reconcile_shards,
    unreconciled,
    verdict_identity_problem,
)
from ..domain.advisory_verdict import (
    AdvisoryInputError,
    cross_check_junit,
    parse_advisory_verdict,
    summarize_junit,
)
from ..domain.remote_validation import (
    JUNIT_REPORT_GLOB,
    REQUEST_PATH,
    ArtifactName,
    ArtifactNameError,
    RemoteRequest,
    RemoteRequestError,
    is_https_url,
    is_name,
    is_object_id,
    parse_artifact_name,
    parse_request,
    verdict_document,
)
from . import remote_push
from .remote_push import GitRunner, RemotePushError, redact, run_git

__all__ = [
    "BACKEND",
    "DISPATCH_WORKFLOW",
    "DISPATCH_WORKFLOW_NAME",
    "WORKFLOW_NAME",
    "DispatchLookup",
    "DispatchedRun",
    "GhActionsBackend",
    "GhResult",
    "DEFAULT_GH_TIMEOUT",
    "GhRunner",
    "DEFAULT_POLL_POLICY",
    "PollPolicy",
    "SeedPins",
    "dispatch_inputs",
    "dispatch_main_with_input",
    "find_dispatched_run",
    "ingest",
    "is_dispatched_run",
    "is_queued_dispatch",
    "is_running_unnamed_dispatch",
    "is_unnamed_dispatch",
    "observed_fields",
    "read_dispatched_run",
    "run_gh",
    "wait_for_run",
]

log = logging.getLogger(__name__)

#: The ``work.validation_remote.backend`` value this implements.
BACKEND = "gh-actions"
#: The validate workflow's ``name:`` (``.github/workflows/validate.yml``).
WORKFLOW_NAME = "validate"
#: The run fields correlation reads; ``jobs`` is added when fetching.
RUN_FIELDS = (
    "databaseId",
    "workflowName",
    "status",
    "conclusion",
    "attempt",
    "headSha",
    "headBranch",
    "event",
)
#: How many of the branch's runs ``gh run list`` returns (a validate ref has one or a few).
LIST_LIMIT = 20
#: GitHub run ``status`` -> the port's :data:`~..contracts.remote_backend.RUN_STATES`.
_STATES: dict[str, RunState] = {
    "requested": "queued",
    "queued": "queued",
    "waiting": "queued",
    "pending": "queued",
    "in_progress": "running",
    "completed": "completed",
}
#: GitHub conclusions the port keeps as they are; every other one (or none) is ``error``.
_KEPT_CONCLUSIONS = frozenset({"success", "failure", "cancelled", "timed_out"})
#: ``gh run download``'s answers when nothing (left) matches: an empty download, not a failure.
_NOTHING_TO_DOWNLOAD = ("no artifact matches", "no valid artifacts")


@dataclass(frozen=True)
class GhResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class GhRunner(Protocol):
    def __call__(self, args: Sequence[str]) -> GhResult: ...


#: Default for ``work.validation_remote.gh_timeout_seconds`` (bh-og176l).
DEFAULT_GH_TIMEOUT = 120.0


def run_gh(args: Sequence[str], timeout: float | None = DEFAULT_GH_TIMEOUT) -> GhResult:
    """The real runner: ``gh`` with the operator's own auth, never prompting, stdin closed.

    ``timeout`` (seconds; ``None`` = unbounded) bounds the call; on expiry the result is a failed
    one (exit 124, "timed out"), which the backend surfaces as a warning and a still-pending run."""
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"}
    try:
        done = subprocess.run(
            ["gh", *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        verb = " ".join(args[:2])
        return GhResult(124, "", f"gh {verb} timed out after {timeout:g}s")
    except OSError as exc:
        return GhResult(127, "", f"cannot run gh: {exc}")
    return GhResult(done.returncode, done.stdout, done.stderr)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Pusher(Protocol):
    """``remote_push.push_request``'s shape: push W for ``request``; return its RunRef."""

    def __call__(
        self,
        config,
        *,
        repo: Path,
        request: RemoteRequest,
        remote: str | None,
        runner: GitRunner,
        clock: Callable[[], datetime],
    ) -> RunRef: ...


@dataclass(frozen=True)
class _Fetched:
    """One completed run's download: the contract's verdicts plus what ``results`` needs."""

    ref: RunRef
    request: RemoteRequest
    verdicts: list[RemoteVerdict]
    refused: dict[ArtifactName, tuple[str, ...]]
    jobs: dict[str, Mapping]


@dataclass
class GhActionsBackend:
    """The ``gh-actions`` RemoteBackend (module docstring).

    ``config`` is the resolved ``work.validation_remote`` section (``RemoteValidationConfig``;
    it must be enabled and usable to push); ``repo`` the local clone W is built in and verified
    against; ``workdir`` where artifacts are downloaded (one fresh folder per fetch).  ``remote``
    is the push target (default ``https://github.com/<repository>.git``).  ``git``, ``gh``,
    ``push`` and ``clock`` are injectable for tests.
    """

    config: object
    repo: Path
    workdir: Path
    remote: str | None = None
    workflow: str = WORKFLOW_NAME
    git: GitRunner = run_git
    gh: GhRunner = run_gh
    push: Pusher = remote_push.push_request
    clock: Callable[[], datetime] = _utcnow
    name: str = field(default=BACKEND, init=False)

    def __post_init__(self) -> None:
        if getattr(self.config, "backend", None) != BACKEND:
            raise ValueError(f"GhActionsBackend needs a {BACKEND} work.validation_remote section")

    # -- the port ---------------------------------------------------------------------------

    def submit(self, request: RemoteRequest) -> RunRef:
        if not isinstance(request, RemoteRequest):
            raise TypeError("submit takes a RemoteRequest")
        try:
            return self.push(
                self.config,
                repo=self.repo,
                request=request,
                remote=self.remote,
                runner=self.git,
                clock=self.clock,
            )
        except RemotePushError as exc:
            raise RemoteBackendError(str(exc)) from None

    def poll(self, ref: RunRef) -> RunStatus:
        self._check(ref)
        if ref.run_id is None:
            found = self._find(ref)
            if found is None:
                return RunStatus(state="queued", run=ref)
            ref = self._status(ref, found).run  # pinned: the id and attempt, validated
        return self._status(ref, self._view(ref, jobs=True))

    def fetch(self, ref: RunRef) -> list[RemoteVerdict]:
        return self._fetch(ref).verdicts

    def cancel(self, ref: RunRef) -> None:
        """Ask GitHub to stop the run (``gh run cancel``); idempotent, asynchronous.

        A run already ``completed`` (finished, or already cancelled) is left alone and no cancel
        is sent.  A cancel GitHub refuses is re-read: when the run completed meanwhile that is
        the idempotent outcome, otherwise the refusal is a :class:`RemoteBackendError` (redacted).
        The run reaches ``completed`` / ``cancelled`` on a later :meth:`poll`.  A run not visible
        yet (no run id found) cannot be cancelled and raises :class:`RemoteBackendError`: the
        caller deletes the validate ref or polls again.
        """
        self._check(ref)
        status = self.poll(ref)
        if status.run.run_id is None:
            raise RemoteBackendError(f"no run of {ref.ref} is visible yet to cancel")
        if status.completed:
            return
        run = status.run
        result = self.gh(["run", "cancel", str(run.run_id), "-R", run.repository])
        if result.returncode == 0:
            return
        if self._status(run, self._view(run, jobs=False)).completed:
            return  # finished (or cancelled) while the request was in flight
        raise RemoteBackendError(
            f"gh run cancel failed ({result.returncode}): "
            f"{redact((result.stderr or result.stdout).strip())[:500]}"
        )

    # -- beyond the port --------------------------------------------------------------------

    def results(self, ref: RunRef) -> list[RemoteVerdict]:
        """Exactly one ingestible verdict per requested shard, in request order; fail closed.

        :meth:`fetch`'s verdicts, plus an ``error`` verdict for every shard with none (its
        ``problems`` name the key, shard, job conclusion and why: no artifact, a refused
        verdict, a plan that never ran it); a ``pass`` whose job did not conclude ``success``
        is forced to ``error``; a verdict the advisory store would refuse becomes an ``error``
        verdict (a genuine ``fail`` keeps ``fail`` without its unusable JUnit).  Raises
        :class:`RemoteRunNotComplete` before completion, like :meth:`fetch`.
        """
        fetched = self._fetch(ref)
        by_shard = {verdict.shard: verdict for verdict in fetched.verdicts}
        plan = fetched.jobs.get("plan")
        out: list[RemoteVerdict] = []
        for shard in fetched.request.shards():
            job = fetched.jobs.get(shard.label)
            verdict = by_shard.get(shard)
            if verdict is None:
                why = fetched.refused.get(shard) or (
                    f"{shard.label}: no {shard.name} artifact ({_job_phrase(job, plan)})",
                )
                out.append(self._error_verdict(fetched, shard, job, why))
                continue
            concluded = job.get("conclusion") if job is not None else None
            if verdict.verdict.get("outcome") == "pass" and concluded != "success":
                verdict = unreconciled(
                    verdict,
                    (
                        *verdict.problems,
                        f"{shard.label}: the verdict says pass but {_job_phrase(job, plan)}",
                    ),
                )
            problem = _store_problem(verdict)
            if problem is not None:
                verdict = self._unusable(fetched, verdict, job, f"{shard.label}: {problem}")
            out.append(verdict)
        return out

    def delete(self, ref: RunRef) -> None:
        """Delete ``ref``'s validate ref from the remote (``remote_push.delete_validate_ref``)."""
        self._check(ref)
        try:
            remote_push.delete_validate_ref(
                self.config, repo=self.repo, ref=ref.ref, remote=self.remote, runner=self.git
            )
        except RemotePushError as exc:
            raise RemoteBackendError(str(exc)) from None

    def prune(self, *, legacy: bool = False) -> list[str]:
        """Delete the remote's expired validate refs (``remote_push.prune_validate_refs``): only
        refs under the configured validate prefix, older than ``prune_after_days``.  ``legacy``
        also sweeps the lane's wrappers left under the legacy base (the one-window migration,
        ``remote_push.sweep_legacy_refs``)."""
        try:
            return remote_push.prune_validate_refs(
                self.config,
                repo=self.repo,
                remote=self.remote,
                runner=self.git,
                clock=self.clock,
                legacy=legacy,
            )
        except RemotePushError as exc:
            raise RemoteBackendError(str(exc)) from None

    # -- correlation ------------------------------------------------------------------------

    def _check(self, ref: RunRef) -> None:
        if not isinstance(ref, RunRef) or ref.backend != self.name:
            raise RemoteBackendError(f"not a {self.name} run ref: {ref!r}")
        if ref.repository != getattr(self.config, "repository", None):
            raise RemoteBackendError(f"run ref repository {ref.repository} is not configured")
        if not ref.ref.startswith("refs/heads/"):
            raise RemoteBackendError(f"run ref {ref.ref} is not a branch")

    def _ours(self, ref: RunRef, run: object) -> bool:
        """Whether ``run`` (gh's JSON) is the validate workflow's push run of W on the ref."""
        return (
            isinstance(run, dict)
            and type(run.get("databaseId")) is int
            and run["databaseId"] >= 1
            and run.get("headSha") == ref.head_sha
            and run.get("headBranch") == ref.ref.removeprefix("refs/heads/")
            and run.get("event") == "push"
            and run.get("workflowName") == self.workflow
        )

    def _find(self, ref: RunRef) -> dict | None:
        runs = self._gh_json(
            [
                "run",
                "list",
                "-R",
                ref.repository,
                "--branch",
                ref.ref.removeprefix("refs/heads/"),
                "--commit",
                ref.head_sha,
                "--event",
                "push",
                "-L",
                str(LIST_LIMIT),
                "--json",
                ",".join(RUN_FIELDS),
            ]
        )
        if not isinstance(runs, list):
            raise RemoteBackendError("gh run list did not print a JSON list")
        ours = [run for run in runs if self._ours(ref, run)]
        # A re-push of the same W supersedes (cancel-in-progress): the newest run is the one.
        return max(ours, key=lambda run: run["databaseId"]) if ours else None

    def _view(self, ref: RunRef, *, jobs: bool) -> dict:
        assert ref.run_id is not None
        fields = (*RUN_FIELDS, "jobs") if jobs else RUN_FIELDS
        run = self._gh_json(
            ["run", "view", str(ref.run_id), "-R", ref.repository, "--json", ",".join(fields)]
        )
        if not self._ours(ref, run) or run["databaseId"] != ref.run_id:
            raise RemoteBackendError(
                f"run {ref.run_url} is not the {self.workflow} push run of {ref.ref} "
                f"at {ref.head_sha[:12]}"
            )
        return run

    def _status(self, ref: RunRef, run: Mapping) -> RunStatus:
        state = _STATES.get(run.get("status"))  # type: ignore[arg-type]
        if state is None:
            raise RemoteBackendError(
                f"run {run.get('databaseId')}: unknown status {run.get('status')!r}"
            )
        # GitHub's run status falls back to "queued" between jobs (the plan job done, the shard
        # jobs waiting for runners); the port's states only move forward, so a run any job of
        # which has started is running.
        if state == "queued" and any(
            isinstance(job, dict) and job.get("status") in ("in_progress", "completed")
            for job in run.get("jobs") or ()
        ):
            state = "running"
        attempt = run.get("attempt")
        if type(attempt) is not int or attempt < 1:
            raise RemoteBackendError(f"run {run['databaseId']}: no attempt number {attempt!r}")
        found = ref.with_run(run["databaseId"], attempt)
        conclusion = _conclusion(run.get("conclusion")) if state == "completed" else None
        return RunStatus(state=state, run=found, conclusion=conclusion)

    def _gh_json(self, args: list[str]) -> object:
        result = self.gh(args)
        if result.returncode != 0:
            raise RemoteBackendError(
                f"gh {' '.join(args[:2])} failed ({result.returncode}): "
                f"{redact((result.stderr or result.stdout).strip())[:500]}"
            )
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise RemoteBackendError(f"gh {' '.join(args[:2])} did not print JSON") from None

    # -- fetch ------------------------------------------------------------------------------

    def _fetch(self, ref: RunRef) -> _Fetched:
        self._check(ref)
        if ref.run_id is None:
            status = self.poll(ref)
            if not status.completed:
                raise RemoteRunNotComplete(f"no completed run for {ref.ref} yet ({status.state})")
            ref = status.run
        view = self._view(ref, jobs=True)
        status = self._status(ref, view)
        if not status.completed:
            raise RemoteRunNotComplete(f"run {ref.run_url} is {status.state}")
        ref = status.run
        request = self._verified_request(ref)
        self.workdir.mkdir(parents=True, exist_ok=True)
        folder = Path(
            tempfile.mkdtemp(prefix=f"run-{ref.run_id}-{ref.run_attempt}-", dir=self.workdir)
        )
        self._download(ref, folder, ["verdict-*", "collect-*"])
        expected = set(request.shards())
        collects = set(request.collects())
        fetched: dict[ArtifactName, RemoteVerdict] = {}
        refused: dict[ArtifactName, tuple[str, ...]] = {}
        documents: dict[str, Mapping | None] = {}
        for artifact in sorted(path for path in folder.iterdir() if path.is_dir()):
            try:
                name = parse_artifact_name(artifact.name)
            except ArtifactNameError:
                log.warning("ignoring artifact %s: not a remote-validation name", artifact.name)
                continue
            if name in collects:
                documents[name.key] = _read_object(artifact / name.collect_file)
                continue
            if name not in expected:
                log.warning("ignoring artifact %s: not in the request", artifact.name)
                continue
            body = _read_object(artifact / name.verdict_file)
            problem = (
                f"{name.verdict_file} is missing or not a JSON object"
                if body is None
                else self._verdict_problem(ref, name, body)
            )
            if problem is not None:
                refused[name] = (f"{name.label}: verdict refused: {problem}",)
                continue
            assert body is not None
            signed = artifact / f"verdict-v2-{name.label}.json"
            fetched[name] = RemoteVerdict(
                shard=name, verdict=body, verdict_v2=signed if signed.is_file() else None
            )
        named = [name for name, verdict in fetched.items() if verdict.verdict.get("junit")]
        if named:
            self._download(ref, folder, [name.sibling("junit").name for name in named])
        for name in named:
            reports = folder / name.sibling("junit").name
            paths = tuple(sorted(reports.glob(JUNIT_REPORT_GLOB))) if reports.is_dir() else ()
            fetched[name] = replace(fetched[name], junit_paths=paths)
        verdicts = [fetched[shard] for shard in request.shards() if shard in fetched]
        for item in request.keys:
            if item.shards == 1:
                continue
            problems = reconcile_shards(ref, item, documents.get(item.key), verdicts)
            if problems:
                verdicts = [
                    unreconciled(verdict, problems) if verdict.shard.key == item.key else verdict
                    for verdict in verdicts
                ]
        jobs = {
            job["name"]: job
            for job in view.get("jobs") or ()
            if isinstance(job, dict) and isinstance(job.get("name"), str)
        }
        return _Fetched(ref, request, verdicts, refused, jobs)

    def _verdict_problem(self, ref: RunRef, name: ArtifactName, body: Mapping) -> str | None:
        identity = verdict_identity_problem(ref, body)
        if identity is not None:
            return identity
        # bh-ggzzgt.3 r3 nit N3: for EVERY verdict, the JSON's key and shard are its artifact's.
        shard = body.get("shard", {"index": 1, "count": 1})
        where = (
            (body.get("key"), shard.get("index"), shard.get("count"))
            if isinstance(shard, dict)
            else (body.get("key"), None, None)
        )
        if where != (name.key, name.index, name.count):
            return f"artifact {name} holds the verdict of {where[0]!r} shard {where[1]}/{where[2]}"
        return None

    def _verified_request(self, ref: RunRef) -> RemoteRequest:
        """W checked (``verify_wrapper``), then its request file: nothing is trusted before."""
        if self.git(["cat-file", "-e", f"{ref.head_sha}^{{commit}}"], cwd=self.repo).returncode:
            # Not built here: bring W in (FETCH_HEAD only, no local ref); verify decides.
            target = self.remote or remote_push.remote_url(ref.repository)
            self.git(["fetch", "--quiet", "--no-tags", target, ref.ref], cwd=self.repo)
        try:
            remote_push.verify_wrapper(self.git, self.repo, ref)
        except RemotePushError as exc:
            raise RemoteBackendError(str(exc)) from None
        shown = self.git(["show", f"{ref.head_sha}:{REQUEST_PATH}"], cwd=self.repo)
        try:
            return parse_request(json.loads(shown.stdout))
        except (RemoteRequestError, ValueError) as exc:
            raise RemoteBackendError(f"request file of {ref.head_sha[:12]}: {exc}") from None

    def _download(self, ref: RunRef, folder: Path, patterns: Sequence[str]) -> None:
        args = ["run", "download", str(ref.run_id), "-R", ref.repository, "-D", str(folder)]
        for pattern in patterns:
            args += ["-p", pattern]
        result = self.gh(args)
        said = (result.stderr + result.stdout).lower()
        if result.returncode != 0 and not any(text in said for text in _NOTHING_TO_DOWNLOAD):
            raise RemoteBackendError(
                f"gh run download {ref.run_id} failed ({result.returncode}): "
                f"{redact((result.stderr or result.stdout).strip())[:500]}"
            )

    # -- fail-closed replacements -----------------------------------------------------------

    def _error_verdict(
        self,
        fetched: _Fetched,
        shard: ArtifactName,
        job: Mapping | None,
        problems: Sequence[str],
    ) -> RemoteVerdict:
        """An ``error`` verdict for ``shard`` of the run, built by the runner's own builder."""
        ref = fetched.ref
        assert ref.run_url is not None
        job_url = job.get("url") if job is not None else None
        body = verdict_document(
            fetched.request,
            shard,
            tree=ref.tree,
            sha=ref.commit,
            backend=self.name,
            run_url=ref.run_url,
            run_attempt=ref.run_attempt,
            job_url=job_url if is_https_url(job_url) else None,
            wall_seconds=0.0,
            exit_code=None,
        )
        return RemoteVerdict(shard=shard, verdict=body, problems=tuple(problems))

    def _unusable(
        self, fetched: _Fetched, verdict: RemoteVerdict, job: Mapping | None, problem: str
    ) -> RemoteVerdict:
        """``verdict`` the store would refuse: a ``fail`` without its JUnit, else an error."""
        problems = (*verdict.problems, problem)
        if verdict.verdict.get("outcome") == "fail":
            body = {k: v for k, v in verdict.verdict.items() if k not in ("junit", "counts")}
            kept = RemoteVerdict(shard=verdict.shard, verdict=body, problems=problems)  # no JUnit
            if _store_problem(kept) is None:
                return kept
        return self._error_verdict(fetched, verdict.shard, job, problems)


def _conclusion(value: object) -> Conclusion:
    """GitHub's conclusion; anything but the four the port keeps (or none at all) is error."""
    return value if value in _KEPT_CONCLUSIONS else "error"  # type: ignore[return-value]


def _job_phrase(job: Mapping | None, plan: Mapping | None) -> str:
    if job is not None:
        return f"its job concluded {job.get('conclusion') or job.get('status') or 'nothing'}"
    if plan is not None and plan.get("conclusion") != "success":
        return f"no job ran it (the plan job concluded {plan.get('conclusion') or 'nothing'})"
    return "no job of the run is named for it"


def _read_object(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _store_problem(verdict: RemoteVerdict) -> str | None:
    """Why the advisory store would refuse ``verdict`` (its own parser and JUnit checks)."""
    try:
        parsed = parse_advisory_verdict(dict(verdict.verdict))
        paths = list(verdict.junit_paths)
        cross_check_junit(parsed, paths, summarize_junit(paths))
    except AdvisoryInputError as exc:
        return str(exc)
    return None


def ingest(
    verdicts: Sequence[RemoteVerdict],
    store: Callable[[Mapping, Sequence[Path]], dict],
) -> list[dict]:
    """Store every verdict (:meth:`GhActionsBackend.results`) as an advisory record; return them.

    ``store`` is ``functools.partial(validation_records.ingest_advisory, hive)`` (the composition
    passes it: this layer does not import the record store).  Every record is ADVISORY.
    """
    return [store(dict(verdict.verdict), list(verdict.junit_paths)) for verdict in verdicts]


# ---- waiting ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class PollPolicy:
    """How :func:`wait_for_run` paces and bounds its polls (seconds; every value overridable).

    The first wait is ``first_delay``, each next one ``factor`` times longer up to
    ``max_delay``.  A run not visible within ``find_within`` or not complete within
    ``complete_within`` (both measured from the first poll) fails closed, and so do
    ``max_poll_errors`` consecutive failed polls.
    """

    first_delay: float = 10.0
    factor: float = 1.5
    max_delay: float = 60.0
    find_within: float = 300.0
    complete_within: float = 3 * 3600.0
    max_poll_errors: int = 3


DEFAULT_POLL_POLICY = PollPolicy()


def wait_for_run(
    backend: RemoteBackend,
    ref: RunRef,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    policy: PollPolicy = DEFAULT_POLL_POLICY,
    observe: Callable[[RunStatus], None] | None = None,
) -> RunStatus:
    """Poll ``ref`` with backoff until its run completes; return the completed status.

    ``clock`` (monotonic seconds) and ``sleep`` are injected, so tests drive the wait without
    sleeping.  Once a poll finds the run, later polls use the pinned id.  ``observe`` sees every
    status.  Raises :class:`RemoteBackendError` when a deadline passes (:class:`PollPolicy`).
    """
    start = clock()
    delay = policy.first_delay
    current = ref
    errors = 0
    while True:
        try:
            status = backend.poll(current)
        except RemoteBackendError:
            errors += 1
            if errors >= policy.max_poll_errors:
                raise
        else:
            errors = 0
            if observe is not None:
                observe(status)
            current = status.run
            if status.completed:
                return status
        elapsed = clock() - start
        if current.run_id is None and elapsed >= policy.find_within:
            raise RemoteBackendError(
                f"no {ref.backend} run for {ref.ref} at {ref.head_sha[:12]} "
                f"after {elapsed:.0f}s; failing closed"
            )
        if elapsed >= policy.complete_within:
            raise RemoteBackendError(
                f"run {current.run_url or ref.ref} did not complete in {elapsed:.0f}s; "
                "failing closed"
            )
        sleep(delay)
        delay = min(delay * policy.factor, policy.max_delay)


# ---- phase 2: the main-with-input dispatch client (bh-rvl3a7) ---------------------------------
#
# Routing entry ``dispatch: main-with-input`` (trust ADR sections 2 and 4; bh-dv4eo
# Recommendation 4).  The wrapper W is pushed exactly as for phase 1 (``submit``), so that W and
# the candidate C are fetchable by sha; then the phase-2 workflow is dispatched ON THE
# INTEGRATION BRANCH with the candidate as an input, and the run is looked up: from the run URL
# gh prints on dispatch (gh >= 2.87; zero list polls, bh-dv4eo E7), else by its ``run-name``
# (``bh-validate <corr>``) in ``gh run list --event workflow_dispatch``.  Either way the run is
# read back and must be the dispatch workflow's ``workflow_dispatch`` run on the branch, named
# for this correlation id.  Auth is gh's own: this never reads, passes or prints a token, and
# every gh message it surfaces passes through ``redact``.

#: The phase-2 workflow file and its ``name:``.
DISPATCH_WORKFLOW = ".github/workflows/validate-dispatch.yml"
DISPATCH_WORKFLOW_NAME = "validate-dispatch"
#: The workflow's ``run-name`` for a correlation id (``run-name: bh-validate ${{ inputs.corr }}``).
DISPATCH_RUN_NAME = "bh-validate {corr}"
#: The run fields the dispatch lookup reads.
DISPATCH_RUN_FIELDS = (*RUN_FIELDS, "displayTitle")
_CORR = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
#: The phase-2 workflow's ``purpose`` input: what the request is for.  It only keys the run's
#: concurrency group, so a gate run and an advisory shadow of one bead never cancel each other.
DISPATCH_PURPOSES = ("gate", "shadow")


@dataclass(frozen=True)
class DispatchLookup:
    """How long the run-name fallback and the post-dispatch read look for a dispatched run.

    ``attempts`` reads, ``delay`` s apart: 40 x 3 s is a ~2 minute window (117 s of sleeping),
    several times the tens of seconds GitHub takes to list or show a freshly dispatched run, and
    still bounded so a run that never appears fails closed.  A gh-actions routing entry sets it
    with ``dispatch_lookup_attempts`` / ``dispatch_lookup_delay_seconds`` (these are the
    defaults); ``gh_timeout_seconds`` bounds one gh call, not this window.
    """

    attempts: int = 40
    delay: float = 3.0


@dataclass(frozen=True)
class DispatchedRun:
    """One phase-2 dispatch, found: the submitted ``run`` with its id and latest attempt.

    ``run`` keeps the pushed wrapper's identity (``ref``, ``head_sha`` = W, ``commit`` = C,
    ``tree``); the run itself executes the integration branch at ``workflow_sha``, the validator
    commit a verifier recomputes the validator digest at.  ``found_by`` is ``dispatch-output`` or
    ``run-list``.
    """

    run: RunRef
    corr: str
    backend: str
    sign: bool
    branch: str
    workflow_sha: str
    found_by: str
    #: Found while still in GitHub's queue (:func:`is_queued_dispatch`): its title is still the
    #: workflow's name, so it is not yet proven to be the run of ``corr`` (bh-1ny163).
    queued: bool = False


_SEED_IDENTITY_PREFIX = "https://github.com/"
_SEED_REF_SUFFIX = "@refs/heads/main"
_HEX64 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class SeedPins:
    """What a dispatch tells the workflow about the leg cache's seed (trust ADR Amendment LC):
    the trust entry's ``pins.seed_identity`` and its ``pins.trusted_root_sha256``.  Sent only
    when the entry pins a ``seed_identity`` (:func:`dispatch_inputs`); without it the workflow's
    legs run exactly as before, cold with cache ``none`` (LC.5)."""

    identity: str
    trusted_root_sha256: str

    def inputs(self) -> dict[str, str]:
        """The two ``workflow_dispatch`` inputs; ValueError on a malformed pin."""
        if not (
            isinstance(self.identity, str)
            and self.identity.startswith(_SEED_IDENTITY_PREFIX)
            and self.identity.count("@refs/heads/") == 1
            and self.identity.endswith(_SEED_REF_SUFFIX)
            and not any(c.isspace() for c in self.identity)
        ):
            raise ValueError("dispatch seed_identity must be a certificate identity on main")
        if not (
            isinstance(self.trusted_root_sha256, str) and _HEX64.fullmatch(self.trusted_root_sha256)
        ):
            raise ValueError("dispatch seed_trusted_root_sha256 must be 64 lowercase hex")
        return {
            "seed_identity": self.identity,
            "seed_trusted_root_sha256": self.trusted_root_sha256,
        }


def dispatch_inputs(
    ref: RunRef,
    *,
    corr: str,
    backend: str,
    sign: bool,
    purpose: str = "gate",
    seed: SeedPins | None = None,
) -> dict[str, str]:
    """The ``workflow_dispatch`` inputs for ``ref``'s pushed wrapper; refuses malformed values.

    ``sha`` is the candidate C, ``wrapper`` the pushed W, ``bead`` the request's, ``corr`` the
    caller's correlation id (a lowercase UUID, from the route ledger), ``backend`` the routing
    entry's NAME (every verdict and collect document names it, and the signer echoes it as
    ``producer.backend``) and ``sign`` whether the run signs (only when the trust entry is
    ``shadow`` or ``accept``, trust ADR section 8).  ``purpose`` (one of
    :data:`DISPATCH_PURPOSES`) is sent only for a ``shadow``: the workflow's input defaults to
    ``gate``, so a gate dispatch is unchanged and still runs on a workflow without the input.
    ``seed`` (:class:`SeedPins`) adds ``seed_identity`` and ``seed_trusted_root_sha256`` only
    when the trust entry pins a seed: without it the inputs are byte for byte what they were.
    """
    if not isinstance(corr, str) or _CORR.fullmatch(corr) is None:
        raise ValueError(f"dispatch corr must be a lowercase UUID: {corr!r}")
    if not is_name(backend):
        raise ValueError(f"dispatch backend must be a routing entry name: {backend!r}")
    if type(sign) is not bool:
        raise ValueError("dispatch sign must be a bool")
    if purpose not in DISPATCH_PURPOSES:
        raise ValueError(f"dispatch purpose must be one of {list(DISPATCH_PURPOSES)}: {purpose!r}")
    inputs = {
        "sha": ref.commit,
        "wrapper": ref.head_sha,
        "bead": ref.bead,
        "corr": corr,
        "backend": backend,
        "sign": "true" if sign else "false",
    }
    if purpose != "gate":
        inputs["purpose"] = purpose
    if seed is not None:
        inputs.update(seed.inputs())
    return inputs


def _printed_run_id(text: str, repository: str) -> int | None:
    """The run id of the first ``https://github.com/<repository>/actions/runs/<id>`` printed."""
    found = re.search(
        rf"https://github\.com/{re.escape(repository)}/actions/runs/([1-9][0-9]*)\b", text
    )
    return int(found.group(1)) if found else None


def _is_dispatched(run: object, *, title: str | None, branch: str, workflow_name: str) -> bool:
    """Whether gh's ``run`` JSON is the dispatch workflow's run of ``title`` on ``branch``."""
    return (
        isinstance(run, dict)
        and type(run.get("databaseId")) is int
        and run["databaseId"] >= 1
        and type(run.get("attempt")) is int
        and run["attempt"] >= 1
        and run.get("event") == "workflow_dispatch"
        and run.get("headBranch") == branch
        and run.get("workflowName") == workflow_name
        and run.get("displayTitle") == title
        and is_object_id(run.get("headSha"))
    )


def is_dispatched_run(
    run: object, *, run_id: int, title: str, branch: str, workflow_name: str
) -> bool:
    """Whether gh's ``run`` JSON is run ``run_id`` itself, the dispatch workflow's run of
    ``title`` on ``branch`` (what :func:`read_dispatched_run` accepts)."""
    return (
        _is_dispatched(run, title=title, branch=branch, workflow_name=workflow_name)
        and isinstance(run, dict)
        and run["databaseId"] == run_id
    )


#: GitHub run statuses of a run no job of which has started.
_NOT_STARTED = frozenset(name for name, state in _STATES.items() if state == "queued")


def is_queued_dispatch(run: object, *, run_id: int, branch: str, workflow_name: str) -> bool:
    """Whether gh's ``run`` JSON is run ``run_id`` of the dispatch workflow on ``branch``, still in
    GitHub's queue (bh-1ny163).

    GitHub evaluates a workflow's ``run-name`` only when the run starts, so until then the run's
    ``displayTitle`` is the workflow's own name.  Such a run is every field of the dispatched run
    but the title, with a not-started status: it is waited on, not refused.  A run with any
    other title (another correlation id: a foreign run) or that has started under the default
    title is not queued."""
    return (
        is_unnamed_dispatch(run, run_id=run_id, branch=branch, workflow_name=workflow_name)
        and isinstance(run, dict)
        and run.get("status") in _NOT_STARTED
    )


#: GitHub run statuses of a run that is running: started, not completed.
_RUNNING = frozenset(name for name, state in _STATES.items() if state == "running")


def is_unnamed_dispatch(run: object, *, run_id: int, branch: str, workflow_name: str) -> bool:
    """Whether gh's ``run`` JSON is run ``run_id`` of the dispatch workflow on ``branch`` showing
    the workflow's own name as its title (GitHub's default title before ``run-name`` is
    evaluated), whatever its status: every field of the dispatched run but the title, which is
    not proven either way (bh-8bqi9a).  A run under any other title is never unnamed."""
    return (
        isinstance(run, dict)
        and run.get("databaseId") == run_id
        and run.get("displayTitle") == workflow_name
        and _is_dispatched(
            {**run, "displayTitle": None}, title=None, branch=branch, workflow_name=workflow_name
        )
    )


def is_running_unnamed_dispatch(
    run: object, *, run_id: int, branch: str, workflow_name: str
) -> bool:
    """:func:`is_unnamed_dispatch` for a run that has started and not completed: GitHub may still
    show the default title for a moment after the run starts (bh-8bqi9a), so such a run is given
    a bounded grace to show its own title before it is refused."""
    return (
        is_unnamed_dispatch(run, run_id=run_id, branch=branch, workflow_name=workflow_name)
        and isinstance(run, dict)
        and run.get("status") in _RUNNING
    )


def _gh_json_or_raise(gh: GhRunner, args: list[str]) -> object:
    result = gh(args)
    if result.returncode != 0:
        raise RemoteBackendError(
            f"gh {' '.join(args[:2])} failed ({result.returncode}): "
            f"{redact((result.stderr or result.stdout).strip())[:500]}"
        )
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise RemoteBackendError(f"gh {' '.join(args[:2])} did not print JSON") from None


def find_dispatched_run(
    gh: GhRunner,
    repository: str,
    *,
    title: str,
    branch: str,
    workflow: str = DISPATCH_WORKFLOW,
    workflow_name: str = DISPATCH_WORKFLOW_NAME,
) -> dict | None:
    """The one ``workflow_dispatch`` run of ``workflow`` on ``branch`` named ``title``, or None.

    One ``gh run list --workflow --event workflow_dispatch --branch`` call; only runs whose JSON
    names exactly that event, branch, workflow name and title count.  Two such runs is a
    :class:`RemoteBackendError`: a correlation id names one dispatch.
    """
    runs = _gh_json_or_raise(
        gh,
        [
            "run",
            "list",
            "-R",
            repository,
            "--workflow",
            Path(workflow).name,
            "--event",
            "workflow_dispatch",
            "--branch",
            branch,
            "-L",
            str(LIST_LIMIT),
            "--json",
            ",".join(DISPATCH_RUN_FIELDS),
        ],
    )
    if not isinstance(runs, list):
        raise RemoteBackendError("gh run list did not print a JSON list")
    ours = [
        run
        for run in runs
        if _is_dispatched(run, title=title, branch=branch, workflow_name=workflow_name)
    ]
    if len(ours) > 1:
        ids = ", ".join(str(run["databaseId"]) for run in ours)
        raise RemoteBackendError(f"more than one dispatched run is named {title!r}: {ids}")
    return ours[0] if ours else None


#: One read and no wait: :func:`read_dispatched_run`'s default when no lookup is given.
_ONE_READ = DispatchLookup(attempts=1, delay=0.0)
#: The run fields a refusal names, as gh observed them, so the ledger says WHY a run was not ours.
_OBSERVED_FIELDS = ("displayTitle", "workflowName", "event", "headBranch", "attempt", "headSha")


#: How much of one observed string a refusal keeps (a ``bh-validate <corr>`` title is 48), so an
#: ordinary refusal names every field; with long values the router's 300-char ledger cap can
#: still cut the tail fields (``attempt``, ``headSha``).
_OBSERVED_CHARS = 60


def observed_fields(view: object) -> str:
    """``view``'s identifying fields as gh answered them, redacted: what a refusal names."""
    return _observed(view)


def _observed(view: object) -> str:
    """``view``'s identifying fields as gh answered them (head sha short), redacted."""
    if not isinstance(view, dict):
        return f"observed a {type(view).__name__}, not a run object"
    parts = []
    for name in _OBSERVED_FIELDS:
        value = view.get(name)
        if isinstance(value, str):
            # Redact before truncating: a cut can drop the ``@`` that marks the userinfo.
            value = redact(value)
            value = value[:12] if name == "headSha" else value[:_OBSERVED_CHARS]
        parts.append(f"{name}={value!r}")
    return redact("observed " + " ".join(parts))


#: How ``gh run view`` words a run that GitHub does not list yet (a 404 from the REST API).
_NOT_FOUND = re.compile(r"HTTP 404|could not find any workflow run", re.IGNORECASE)

#: Stands in for the view of a read that answered not-found, so the refusal names it.
_NOT_FOUND_VIEW: dict = {"displayTitle": "<not found: HTTP 404>"}


def _view_or_not_found(gh: GhRunner, args: list[str]) -> object:
    """One ``gh run view`` read: its JSON, or ``_NOT_FOUND_VIEW`` when gh answered 404."""
    result = gh(args)
    if result.returncode != 0 and _NOT_FOUND.search(f"{result.stderr}\n{result.stdout}"):
        return _NOT_FOUND_VIEW
    return _gh_json_or_raise(lambda _args: result, args)


def read_dispatched_run(
    gh: GhRunner,
    repository: str,
    run_id: int,
    *,
    title: str,
    branch: str,
    workflow_name: str = DISPATCH_WORKFLOW_NAME,
    lookup: DispatchLookup = _ONE_READ,
    sleep: Callable[[float], None] = time.sleep,
    queued_ok: bool = False,
) -> dict:
    """``gh run view <run_id>``, refused unless it is the dispatched run of ``title``.

    It must be run ``run_id`` itself, the ``workflow_name`` workflow's ``workflow_dispatch`` run
    on ``branch``, named ``title``, with an attempt number and a head sha (the commit of
    ``branch`` the run executes).  A run read just after its dispatch can still show GitHub's
    default title or no attempt yet, so the read is repeated up to ``lookup.attempts`` times with
    ``sleep(lookup.delay)`` (injected) between until it is that run;
    with no ``lookup`` it is one read (``_ONE_READ``).
    A not-found answer (HTTP 404: the run id is not visible yet) counts as "not the dispatched
    run yet" and is re-read the same way; any other gh error raises on the first read.
    With ``queued_ok`` a run still in GitHub's queue (:func:`is_queued_dispatch`: the workflow's
    name as its title, not started) is returned at once, its title unproven: the caller waits on
    it and proves the title once it starts (bh-1ny163).  A run of another title is never queued.
    Raises :class:`RemoteBackendError` otherwise, naming the fields gh last answered.
    """
    attempts = max(lookup.attempts, 1)
    args = ["run", "view", str(run_id), "-R", repository, "--json", ",".join(DISPATCH_RUN_FIELDS)]
    view: object = None
    for attempt in range(attempts):
        view = _view_or_not_found(gh, args)
        if _is_dispatched(view, title=title, branch=branch, workflow_name=workflow_name):
            break
        if queued_ok and is_queued_dispatch(
            view, run_id=run_id, branch=branch, workflow_name=workflow_name
        ):
            break
        if attempt + 1 < attempts:
            sleep(lookup.delay)
    else:
        reads = "1 read" if attempts == 1 else f"{attempts} reads"
        # The observed fields lead: the ledger bounds a reason, and they are what explains it.
        raise RemoteBackendError(
            f"run {run_id} refused after {reads}, {_observed(view)}; not the {workflow_name} "
            f"workflow_dispatch run {title!r} on {branch}"
        )
    assert isinstance(view, dict)
    if view["databaseId"] != run_id:
        raise RemoteBackendError(f"gh run view {run_id} answered for run {view['databaseId']}")
    return view


def dispatch_command(
    ref: RunRef,
    *,
    corr: str,
    backend: str,
    sign: bool,
    purpose: str,
    seed: SeedPins | None,
    branch: str,
    workflow: str,
) -> list[str]:
    """The ``gh workflow run`` that dispatches ``ref``'s pushed wrapper on ``branch``."""
    if not isinstance(ref, RunRef) or ref.run_id is not None:
        raise RemoteBackendError("dispatch takes a submitted RunRef whose run is not found yet")
    try:
        inputs = dispatch_inputs(
            ref, corr=corr, backend=backend, sign=sign, purpose=purpose, seed=seed
        )
    except ValueError as exc:
        raise RemoteBackendError(str(exc)) from None
    args = ["workflow", "run", Path(workflow).name, "-R", ref.repository, "--ref", branch]
    for name, value in inputs.items():
        args += ["-f", f"{name}={value}"]
    return args


def dispatch_main_with_input(
    ref: RunRef,
    *,
    corr: str,
    backend: str,
    sign: bool = False,
    purpose: str = "gate",
    seed: SeedPins | None = None,
    branch: str = "main",
    gh: GhRunner = run_gh,
    workflow: str = DISPATCH_WORKFLOW,
    workflow_name: str = DISPATCH_WORKFLOW_NAME,
    lookup: DispatchLookup = DispatchLookup(),  # noqa: B008 - frozen, immutable default
    sleep: Callable[[float], None] = time.sleep,
    queued_ok: bool = False,
) -> DispatchedRun:
    """Dispatch the phase-2 workflow on ``branch`` for ``ref``'s pushed wrapper; find its run.

    ``ref`` is what ``submit`` returned (W pushed, no run yet).  ``gh workflow run <workflow>
    --ref <branch> -f sha=C -f wrapper=W -f bead -f corr -f backend -f sign`` (and ``-f
    purpose=shadow`` for an advisory shadow, :func:`dispatch_inputs`), then the run id
    from the URL gh printed, else :func:`find_dispatched_run` by the run name, polled up to
    ``lookup.attempts`` times with ``sleep`` (injected) between.  The run found is read back
    (``gh run view``, again up to ``lookup.attempts`` reads, :func:`read_dispatched_run`) and
    must be the dispatch workflow's ``workflow_dispatch`` run on ``branch`` named for ``corr``.
    With ``queued_ok`` a run still in GitHub's queue is returned at once with ``queued`` set
    (:func:`read_dispatched_run`).
    Raises :class:`RemoteBackendError` (redacted) when the dispatch is refused, the run is not
    found in time, or the run found is not that run.
    """
    args = dispatch_command(
        ref,
        corr=corr,
        backend=backend,
        sign=sign,
        purpose=purpose,
        seed=seed,
        branch=branch,
        workflow=workflow,
    )
    result = gh(args)
    if result.returncode != 0:
        raise RemoteBackendError(
            f"gh workflow run failed ({result.returncode}): "
            f"{redact((result.stderr or result.stdout).strip())[:500]}"
        )
    title = DISPATCH_RUN_NAME.format(corr=corr)
    run_id = _printed_run_id(f"{result.stdout}\n{result.stderr}", ref.repository)
    found_by = "dispatch-output"
    if run_id is None:
        found_by = "run-list"
        for attempt in range(max(lookup.attempts, 1)):
            found = find_dispatched_run(
                gh,
                ref.repository,
                title=title,
                branch=branch,
                workflow=workflow,
                workflow_name=workflow_name,
            )
            if found is not None:
                run_id = found["databaseId"]
                break
            if attempt + 1 < lookup.attempts:
                sleep(lookup.delay)
        if run_id is None:
            raise RemoteBackendError(
                f"no {workflow_name} run named {title!r} on {branch} after "
                f"{lookup.attempts} lookups; failing closed"
            )
    view = read_dispatched_run(
        gh,
        ref.repository,
        run_id,
        title=title,
        branch=branch,
        workflow_name=workflow_name,
        lookup=lookup,
        sleep=sleep,
        queued_ok=queued_ok,
    )
    return DispatchedRun(
        run=ref.with_run(run_id, view["attempt"]),
        corr=corr,
        backend=backend,
        sign=sign,
        branch=branch,
        workflow_sha=view["headSha"],
        found_by=found_by,
        queued=view.get("displayTitle") != title,
    )
