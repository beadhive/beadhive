"""Push the validate ref for a submitted commit, verify the wrapper, prune old refs (bh-ggzzgt.4).

Behind ``work.validation_remote`` (off by default).  For a bead's exact submitted commit C this
builds a **wrapper commit W** -- single parent C, tree = C's tree plus the request file
(:data:`REQUEST_PATH`, from :func:`dump_request`) -- and force-pushes it to
``<ref_prefix><bead>-<first 12 hex of C>`` (:func:`validate_ref_name`; by default
``refs/heads/bh/validate/<bead>-<12 hex>``).  bh-ggzzgt.5's
``RemoteBackend.submit`` calls :func:`push_validate_ref` and gets back the :class:`RunRef` it
needs (through :func:`push_request`, which pushes the backend's own ``RemoteRequest``); before
trusting any result it calls :func:`verify_wrapper`, and :func:`delete_validate_ref` removes one
ref when its results are in.  Nothing here is wired into ``bh work submit`` (bh-lzr6j6) and
nothing polls or fetches results (that is ``remote_backend_gh``, bh-ggzzgt.5).

Standing operator rule, enforced in code: **only refs under the effective validate-ref base**
(``work.validation_remote.ref_base``, default ``refs/heads/bh/validate/``, bh-am7yv4) **are ever
pushed** (force or delete), never merged, never a PR.  Every push this module makes -- create and
prune -- goes through the single choke point :func:`_push`, which calls
:func:`assert_validate_target` on every destination and refuses anything else with
:class:`RemotePushError` before git runs.  The one exception is the one-window migration sweep
(:func:`sweep_legacy_refs`): it may only DELETE exact ``<bead>-<12 hex>`` lane wrappers directly
under the legacy base ``refs/heads/validate/``, through the same choke point.

Auth is whatever git already has (credential helper, ssh agent, remote config); this never
reads, stores or prints a token.  Every command line, git message, exception and log line passes
through :func:`redact`, which strips URL userinfo.  Git is reached only through an injectable
``GitRunner`` and time only through an injectable clock, so the tests prove "no network call when
disabled" with a spy and age pruning without sleeping.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from beadhive.modules.config.contracts import ref_base_problem

from ..contracts.remote_backend import RunRef
from ..domain.remote_validation import (
    LEGACY_REF_PREFIX,
    REF_PREFIX,
    REQUEST_PATH,
    KeyRequest,
    RemoteRequest,
    RemoteRequestError,
    dump_request,
    parse_request,
    parse_validate_ref,
    validate_ref_name,
)

__all__ = [
    "PHASE2_WRAPPER_SUBJECT",
    "WRAPPER_SUBJECT",
    "GitResult",
    "GitRunner",
    "RemotePushError",
    "WrapperMismatch",
    "DEFAULT_GIT_TIMEOUT",
    "DEFAULT_PUSH_TIMEOUT",
    "assert_validate_target",
    "bounded_git_runner",
    "build_wrapper",
    "delete_validate_ref",
    "prune_validate_refs",
    "push_request",
    "push_validate_ref",
    "redact",
    "ref_base_of",
    "remote_url",
    "run_git",
    "sweep_legacy_refs",
    "verify_wrapper",
]

log = logging.getLogger(__name__)

_USERINFO = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]*@")
_PRUNE_NAMESPACE = "refs/bh-validate-prune/"
_WRAPPER_SUBJECT = "chore(validate): request advisory remote validation"
#: W's message for a phase-1 request (the push itself starts the ``validate`` workflow).
WRAPPER_SUBJECT = _WRAPPER_SUBJECT
#: The wrapper subject for a phase-2 (``dispatch: main-with-input``) request.  Its W is pushed
#: under the validate-ref base only so W and C are fetchable by sha; the run that matters is
#: the dispatched ``validate-dispatch`` workflow.  ``[skip ci]`` in the pushed head commit's
#: message is GitHub's documented way to start no ``on: push`` workflow for that push, so the
#: phase-1 ``validate`` workflow (``on: push: branches: ["bh/validate/**"]``) does not also run the
#: request on runner budget.  ``workflow_dispatch`` runs are not affected by it.  The message is
#: in no trust input: ``verify_wrapper`` checks W's parent and tree, and the attestation binds
#: W's sha, never its message.
PHASE2_WRAPPER_SUBJECT = "chore(validate): request phase-2 remote validation [skip ci]"


class RemotePushError(RuntimeError):
    """A push, build or prune step refused or failed.  Its message is already redacted."""


class WrapperMismatch(RemotePushError):
    """The ref's wrapper commit is not exactly C plus the request file: results are not trusted."""


@dataclass(frozen=True)
class GitResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class GitRunner(Protocol):
    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> GitResult: ...


def redact(text: str) -> str:
    """``text`` with any URL userinfo (``user:token@``) removed: ``https://***@host/...``."""
    return _USERINFO.sub(r"\g<scheme>***@", text)


#: Defaults for ``work.validation_remote``'s ``git_timeout_seconds`` / ``push_timeout_seconds``
#: (bh-og176l): every git call the lane makes is bounded; a transfer (push, fetch) gets longer.
DEFAULT_GIT_TIMEOUT = 60.0
DEFAULT_PUSH_TIMEOUT = 300.0
_TRANSFER_VERBS = frozenset({"push", "fetch"})


def run_git(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    input: str | None = None,
    timeout: float | None = DEFAULT_GIT_TIMEOUT,
) -> GitResult:
    """The real runner: ``git`` with the caller's own auth, never prompting on a terminal.

    No prompt can block it: the terminal prompt and Git Credential Manager's interactive mode are
    off, and stdin is ``/dev/null`` unless ``input`` is given.  ``timeout`` (seconds; ``None``
    = unbounded) bounds the call: on expiry the child is killed and the result is a failed one
    (exit 124, "timed out"), which callers already surface as a warning."""
    merged = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", **(env or {})}
    stdin = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=merged,
        **stdin,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    return GitResult(done.returncode, done.stdout, done.stderr)


def bounded_git_runner(
    git_timeout: float = DEFAULT_GIT_TIMEOUT, push_timeout: float = DEFAULT_PUSH_TIMEOUT
) -> GitRunner:
    """:func:`run_git` with the configured bounds: ``push_timeout`` for push and fetch (they
    move data), ``git_timeout`` for every other call.  A timeout is a failed :class:`GitResult`
    (exit 124), never an exception."""

    def runner(
        args: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> GitResult:
        bound = push_timeout if args and args[0] in _TRANSFER_VERBS else git_timeout
        try:
            return run_git(args, cwd=cwd, env=env, input=input, timeout=bound)
        except subprocess.TimeoutExpired:
            verb = args[0] if args else "git"
            return GitResult(124, "", f"git {verb} timed out after {bound:g}s")

    return runner


def _git(
    runner: GitRunner,
    repo: Path,
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    input: str | None = None,
) -> str:
    log.debug("git %s", redact(" ".join(args)))
    res = runner(list(args), cwd=repo, env=env, input=input)
    if res.returncode != 0:
        detail = redact((res.stderr or res.stdout).strip())
        raise RemotePushError(
            f"git {redact(' '.join(args[:1]))} failed ({res.returncode}): {detail}"
        )
    return res.stdout


def remote_url(repository: str) -> str:
    """The default push URL for ``owner/name``: plain https, auth from the credential helper."""
    return f"https://github.com/{repository}.git"


# ---- the single choke point ------------------------------------------------------------------


def ref_base_of(config) -> str:
    """The effective validate-ref base of ``config`` (its ``ref_base``; :data:`REF_PREFIX` for
    a section shape that predates the field)."""
    return str(getattr(config, "ref_base", REF_PREFIX))


def assert_validate_target(ref: str, *, prefix: str = REF_PREFIX, base: str = REF_PREFIX) -> None:
    """Refuse (``RemotePushError``) any destination that is not a validate ref under ``prefix``,
    or a ``prefix`` that is not the effective ``base`` or a sub-prefix of it.

    The base's full config hard limits (``ref_base_problem``: shape, a valid ref name, never
    ``refs/heads/main`` or ``refs/heads/wt/``) are applied again here, so a base that reaches
    this choke point without passing config validation is refused before git runs."""
    try:
        problem = ref_base_problem(base)
        if problem is not None:
            raise ValueError(f"base {base!r} {problem}")
        if not prefix.startswith(base) or not prefix.endswith("/"):
            raise ValueError(f"prefix must be under {base}: {prefix!r}")
        parse_validate_ref(ref, prefix=prefix)
    except ValueError as exc:
        raise RemotePushError(
            f"refusing to push {redact(ref)!r}: only {redact(base)}* may be pushed ({exc})"
        ) from None


def _push(
    runner: GitRunner,
    repo: Path,
    remote: str,
    targets: Sequence[tuple[str, str | None]],
    *,
    prefix: str,
    base: str = REF_PREFIX,
) -> None:
    """Every push: ``targets`` are ``(ref, sha)`` (force-create) or ``(ref, None)`` (delete).

    Each ref is checked by :func:`assert_validate_target` against ``prefix`` and the effective
    ``base`` BEFORE any git invocation; one bad target refuses the whole push.  Never
    ``--no-verify``; force is only ever applied to a validate ref."""
    for ref, _ in targets:
        assert_validate_target(ref, prefix=prefix, base=base)
    if not targets:
        return
    refspecs = [f"+{sha}:{ref}" if sha is not None else f":{ref}" for ref, sha in targets]
    _git(runner, repo, ["push", "--quiet", remote, *refspecs])


# ---- wrapper commit --------------------------------------------------------------------------


def build_wrapper(
    runner: GitRunner,
    repo: Path,
    request: RemoteRequest,
    *,
    when: datetime,
    index_dir: Path | None = None,
    subject: str = _WRAPPER_SUBJECT,
) -> str:
    """Create W (parent ``request.commit``; tree = C's tree + the request file); return its sha.

    Pure object creation in ``repo`` (no network, no ref update, the working tree and index
    untouched -- a throwaway index file is used).  ``when`` stamps author and committer;
    ``subject`` is W's message (:data:`PHASE2_WRAPPER_SUBJECT` for a phase-2 request)."""
    commit = request.commit
    tree = _git(runner, repo, ["rev-parse", "--verify", f"{commit}^{{tree}}"]).strip()
    if tree != request.tree:
        raise RemotePushError(f"request tree {request.tree} is not the tree of commit {commit}")
    present = _git(runner, repo, ["ls-tree", "-r", "--name-only", commit, "--", REQUEST_PATH])
    if present.strip():
        raise RemotePushError(f"commit {commit} already contains {REQUEST_PATH}; refusing")
    blob = _git(runner, repo, ["hash-object", "-w", "--stdin"], input=dump_request(request)).strip()
    with tempfile.TemporaryDirectory(dir=index_dir) as scratch:
        env = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
        _git(runner, repo, ["read-tree", commit], env=env)
        _git(
            runner,
            repo,
            ["update-index", "--add", "--cacheinfo", f"100644,{blob},{REQUEST_PATH}"],
            env=env,
        )
        wrapped = _git(runner, repo, ["write-tree"], env=env).strip()
    stamp = f"{int(when.timestamp())} +0000"
    env = {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    sha = _git(
        runner,
        repo,
        ["commit-tree", wrapped, "-p", commit, "-m", subject],
        env=env,
    ).strip()
    return sha


def verify_wrapper(runner: GitRunner, repo: Path, ref: RunRef) -> None:
    """Fail closed (:class:`WrapperMismatch`) unless ``ref.head_sha`` is exactly C plus the request.

    bh-ggzzgt.5 calls this before trusting any result.  W's only parent must be ``ref.commit``;
    ``ref.tree`` must be C's tree; W must differ from C by exactly one added path,
    :data:`REQUEST_PATH`; and that file must parse and name this commit, tree and bead.
    ``repo`` must hold the objects (they do after :func:`push_validate_ref` built W there)."""

    def bad(why: str) -> WrapperMismatch:
        return WrapperMismatch(f"validate wrapper {ref.head_sha[:12]} for {ref.ref}: {why}")

    try:
        parents = _git(runner, repo, ["rev-list", "--parents", "-n", "1", ref.head_sha]).split()
        if parents[1:] != [ref.commit]:
            raise bad(f"parents are {parents[1:]}, expected exactly [{ref.commit}]")
        c_tree = _git(runner, repo, ["rev-parse", "--verify", f"{ref.commit}^{{tree}}"]).strip()
        if c_tree != ref.tree:
            raise bad(f"commit tree {c_tree} is not the requested tree {ref.tree}")
        diff = _git(
            runner,
            repo,
            ["diff-tree", "-r", "--no-renames", "--name-status", ref.commit, ref.head_sha],
        )
        changes = [line.split("\t") for line in diff.splitlines() if line.strip()]
        if changes != [["A", REQUEST_PATH]]:
            raise bad(f"differs from the commit by {changes}, expected only {REQUEST_PATH} added")
        text = _git(runner, repo, ["show", f"{ref.head_sha}:{REQUEST_PATH}"])
        request = parse_request(json.loads(text))
    except (RemoteRequestError, ValueError) as exc:
        raise bad(f"request file is not valid: {redact(str(exc))}") from None
    except RemotePushError as exc:
        if isinstance(exc, WrapperMismatch):
            raise
        raise bad(redact(str(exc))) from None
    if (request.commit, request.tree, request.bead) != (ref.commit, ref.tree, ref.bead):
        raise bad("request file does not name this commit, tree and bead")


# ---- push ------------------------------------------------------------------------------------


def push_validate_ref(
    config,
    *,
    repo: Path,
    bead: str,
    commit: str,
    requester: str,
    remote: str | None = None,
    runner: GitRunner = run_git,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> RunRef | None:
    """Push W for candidate ``commit`` to its validate ref; return its :class:`RunRef` (no run yet).

    ``config`` is the resolved ``work.validation_remote`` section (``RemoteValidationConfig``).
    Disabled returns ``None`` having touched neither git nor the network.  An enabled section
    with problems (``config.problems()``) is refused, never guessed.  ``remote`` defaults to
    ``https://github.com/<repository>.git``; a name or URL may be passed (userinfo is
    redacted wherever it would surface).  Only the one validate ref is written."""
    if not config.enabled:
        return None
    _usable(config)
    commit_sha = _git(runner, repo, ["rev-parse", "--verify", f"{commit}^{{commit}}"]).strip()
    tree = _git(runner, repo, ["rev-parse", "--verify", f"{commit_sha}^{{tree}}"]).strip()
    request = RemoteRequest(
        tree=tree,
        commit=commit_sha,
        bead=bead,
        requester=requester,
        keys=tuple(KeyRequest(key, config.shard_count(key)) for key in config.keys),
        max_parallel=config.max_parallel,
    )
    return push_request(
        config, repo=repo, request=request, remote=remote, runner=runner, clock=clock
    )


def push_request(
    config,
    *,
    repo: Path,
    request: RemoteRequest,
    remote: str | None = None,
    runner: GitRunner = run_git,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    subject: str = _WRAPPER_SUBJECT,
) -> RunRef:
    """Push W for an already-built ``request`` (``RemoteBackend.submit``); return its RunRef.

    The second half of :func:`push_validate_ref`: ``config`` supplies only the repository, the
    backend name and the ref prefix, and must be enabled and usable.  W is built and checked
    with :func:`verify_wrapper` BEFORE anything is pushed, so a wrapper that is not exactly C
    plus the request file never reaches the remote.  ``subject`` is W's message
    (:data:`PHASE2_WRAPPER_SUBJECT` keeps the push from starting the phase-1 workflow)."""
    if not config.enabled:
        raise RemotePushError("work.validation_remote is disabled; nothing is pushed")
    _usable(config)
    base = ref_base_of(config)
    ref_name = validate_ref_name(request.bead, request.commit, prefix=config.ref_prefix, base=base)
    assert_validate_target(ref_name, prefix=config.ref_prefix, base=base)
    wrapper = build_wrapper(runner, repo, request, when=clock(), subject=subject)
    run_ref = RunRef(
        backend=config.backend,
        repository=config.repository,
        ref=ref_name,
        head_sha=wrapper,
        commit=request.commit,
        tree=request.tree,
        bead=request.bead,
    )
    verify_wrapper(runner, repo, run_ref)
    target = remote or remote_url(config.repository)
    _push(runner, repo, target, [(ref_name, wrapper)], prefix=config.ref_prefix, base=base)
    log.info("pushed %s for %s", ref_name, request.bead)
    return run_ref


def delete_validate_ref(
    config,
    *,
    repo: Path,
    ref: str,
    remote: str | None = None,
    runner: GitRunner = run_git,
) -> None:
    """Delete the one validate ``ref`` from the remote (its results are in, or it is abandoned).

    Like every push here it goes through :func:`_push`, so anything outside ``config.ref_prefix``
    (and its ``ref_base``) is refused before git runs; a failed push raises
    :class:`RemotePushError`, and so does a disabled section (nothing touches the remote
    then)."""
    if not config.enabled:
        raise RemotePushError("work.validation_remote is disabled; nothing is deleted")
    _usable(config)
    target = remote or remote_url(config.repository)
    _push(runner, repo, target, [(ref, None)], prefix=config.ref_prefix, base=ref_base_of(config))
    log.info("deleted %s", ref)


def _usable(config) -> None:
    problems = config.problems()
    if problems:
        raise RemotePushError("work.validation_remote is unusable: " + "; ".join(problems))


# ---- prune -----------------------------------------------------------------------------------


def prune_validate_refs(
    config,
    *,
    repo: Path,
    remote: str | None = None,
    runner: GitRunner = run_git,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    legacy: bool = False,
) -> list[str]:
    """Delete remote validate refs whose tip commit is older than ``prune_after_days``; return them.

    Age is the committer time of the ref's tip (W) against ``clock()``.  Only refs under
    ``config.ref_prefix`` that parse as validate refs are considered; everything else on the
    remote is ignored.  Deletion goes through :func:`_push`, so it too is confined to the
    validate namespace.  ``legacy`` (the one-window migration, :func:`sweep_legacy_refs`) also
    deletes the lane's wrappers left under the legacy base.  Disabled returns ``[]`` without
    touching git."""
    if not config.enabled:
        return []
    _usable(config)
    prefix = config.ref_prefix
    target = remote or remote_url(config.repository)
    cutoff = clock() - timedelta(days=config.prune_after_days)
    expired = sorted(
        ref
        for ref, stamp, _subject in _remote_tips(runner, repo, target, prefix)
        if datetime.fromtimestamp(stamp, tz=UTC) < cutoff
    )
    _push(
        runner,
        repo,
        target,
        [(ref, None) for ref in expired],
        prefix=prefix,
        base=ref_base_of(config),
    )
    if legacy:
        expired += sweep_legacy_refs(config, repo=repo, remote=remote, runner=runner)
    return expired


#: The subjects a lane wrapper W carries: the only commits the legacy sweep will delete a ref to.
_LANE_WRAPPER_SUBJECTS = frozenset({_WRAPPER_SUBJECT, PHASE2_WRAPPER_SUBJECT})


def sweep_legacy_refs(
    config,
    *,
    repo: Path,
    remote: str | None = None,
    runner: GitRunner = run_git,
) -> list[str]:
    """Delete the lane's own refs left under the legacy base ``refs/heads/validate/``; return them.

    The one-window migration of bh-am7yv4 (docs/runbooks/validation-routing-migration.md): when
    the effective ``ref_base`` is no longer the legacy base, refs the lane pushed there before
    the upgrade would otherwise be stranded.  Only a ref named exactly
    ``refs/heads/validate/<bead>-<12 hex>`` (nothing nested, so ``shadow/`` and any sub-prefix
    are untouched) whose tip is a lane wrapper commit (its subject is the wrapper's) is deleted;
    every other ref under the legacy base is left alone.  Deletion only, through :func:`_push`
    with the legacy base as its root.  The caller decides when the window is open
    (``advisory_lane.prune_if_due``).  Disabled, or a base that IS the legacy one: ``[]``."""
    if not config.enabled:
        return []
    _usable(config)
    if ref_base_of(config) == LEGACY_REF_PREFIX:
        return []
    target = remote or remote_url(config.repository)
    stranded = sorted(
        ref
        for ref, _stamp, subject in _remote_tips(
            runner, repo, target, LEGACY_REF_PREFIX, exact=True
        )
        if subject in _LANE_WRAPPER_SUBJECTS
    )
    _push(
        runner,
        repo,
        target,
        [(ref, None) for ref in stranded],
        prefix=LEGACY_REF_PREFIX,
        base=LEGACY_REF_PREFIX,
    )
    if stranded:
        log.info("swept %d legacy validate ref(s)", len(stranded))
    return stranded


def _remote_tips(
    runner: GitRunner, repo: Path, target: str, prefix: str, *, exact: bool = False
) -> list[tuple[str, int, str]]:
    """``(ref, tip committer unix time, tip subject)`` of every validate ref directly under
    ``prefix`` on ``target``; anything that does not parse as a validate ref is skipped.  ``exact``
    also skips ``shadow/`` names (the legacy sweep matches only exact lane names)."""
    listing = _git(runner, repo, ["ls-remote", "--refs", target, f"{prefix}*"])
    remote_refs = set()
    for line in listing.splitlines():
        _sha, _, name = line.partition("\t")
        if exact and name.removeprefix(prefix).startswith("shadow/"):
            continue
        try:
            parse_validate_ref(name, prefix=prefix)
        except ValueError:
            continue
        remote_refs.add(name)
    if not remote_refs:
        return []
    # Bring the tips (and so their committer dates) in under a private local namespace.
    try:
        _git(
            runner,
            repo,
            ["fetch", "--quiet", "--no-tags", target, f"+{prefix}*:{_PRUNE_NAMESPACE}*"],
        )
        dated = _git(
            runner,
            repo,
            [
                "for-each-ref",
                "--format=%(refname) %(committerdate:unix) %(subject)",
                _PRUNE_NAMESPACE,
            ],
        )
    finally:
        _drop_local_namespace(runner, repo)
    tips = []
    for line in dated.splitlines():
        local, _, rest = line.partition(" ")
        stamp, _, subject = rest.partition(" ")
        ref = prefix + local[len(_PRUNE_NAMESPACE) :]
        if ref not in remote_refs or not stamp.isdigit():
            continue
        tips.append((ref, int(stamp), subject))
    return tips


def _drop_local_namespace(runner: GitRunner, repo: Path) -> None:
    res = runner(
        ["for-each-ref", "--format=%(refname)", _PRUNE_NAMESPACE], cwd=repo, env=None, input=None
    )
    for name in res.stdout.split():
        runner(["update-ref", "-d", name], cwd=repo, env=None, input=None)
