"""`ws bd …` — a workspace-aware passthrough to beads, with optional hive routing.

Plain: forwards to `bd` in the current dir, intercepting `create` (and `import`) to auto-apply
the provider/org/repo triplet (ports bdc). `-a`/`-r` route across hives (requires git_workspace).

This module doubles as the `bd` (Dolt) `Engine` adapter (bh-dw3e.5, see `engine.py`): `run()`
(and `json()`, which is built on it) is the shared bd-invocation helper every other module calls,
and it routes through `engine.get_engine().passthrough` — today always `BdEngine`, so this is
extraction-only, no behavior change.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import importlib
import json as _json
import os
import sys
import tempfile
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Protocol

import typer

from . import config, guard, registry, route, validate
from . import run as _runmod
from .identity import resolve_actor, workspace_identity
from .run import run as _run


def _cli() -> Any:
    """The ``beadhive_bd_cli`` package, resolved lazily by name — the same ``importlib`` lookup
    :func:`beadhive.bd_cli.package` makes, repeated here because :mod:`beadhive.bd_cli` imports
    this module (it is the package's transport)."""
    return importlib.import_module("beadhive_bd_cli")


def names_bead(desc: str, bead: str) -> bool:
    """True iff `desc` names `bead` as a whole id rather than as a prefix of a longer sibling
    (bh-1vvdp) — ``beadhive_bd_cli.names_bead``, the one anchored matcher."""
    return bool(_cli().names_bead(desc, bead))


def routes(cwd: Any) -> Any:
    """Named compatibility routes bound directly to this module's invocation transport.

    Cycle-heavy legacy facades such as :mod:`beadhive.worktree` already depend on this module.
    Composing there avoids a second edge through :mod:`beadhive.bd_cli` while keeping every argv
    shape owned by ``beadhive-bd-cli``.

    When a seam holding an open Beads session for ``cwd``'s hive bound its writes
    (:func:`serving_writes`, bh-tue9d1), the api-ready write routes (label add/remove, comment
    add, dependency add/remove, one-key metadata document) are answered over that session through
    the operation matrix; every other route, and any write the session declines before sending,
    is the CLI route it always was.
    """
    return wrap_routes(_cli().CliRoutes(sys.modules[__name__], cwd), cwd)


def run(
    args,
    cwd,
    actor="",
    capture=False,
    text_input=None,
    pin_process_cwd=False,
    *,
    timeout=120.0,
    env=None,
    hive_aware=True,
    no_work_markers=(),
    forward=None,
    timeout_info=None,
):
    """Run a `bd` subcommand scoped to the hive via `-C <cwd>` (so the right Beads DB is hit
    regardless of the process cwd / `--hive`). Prepends `--actor <name>` for the audit trail;
    `text_input` feeds stdin (e.g. a JSONL record for `bd import -`). The one shared bd-invocation
    helper the work/plan/triage/report layers all call — routed through the configured bounded
    `Engine.invoke` seam (bh-dw3e.5; `bd` is the only engine today).

    `pin_process_cwd=True` (bh-s08me): also pins the CHILD PROCESS's real cwd to `cwd`, for a
    GIT-CONFIG-backed key (e.g. `beads.role`) that `-C` alone does not scope — see
    `Engine.passthrough`'s docstring. Leave False for ordinary beads-DB commands, which `-C`
    already scopes correctly. ``hive_aware=False`` is the explicit ambient/process-cwd variant;
    ``capture=False`` streams; and ``no_work_markers`` promotes bd's known exit-0 failure reports
    into an ordinary non-zero completed result. ``forward`` (default: ``hive_aware``) routes a
    forwarded checkout's bd to the hive's primary; the passthrough sets it (bh-7yuny)."""
    from . import engine  # lazy: engine imports bd, so keep the cycle import-safe

    extra = {"timeout_info": timeout_info} if timeout_info is not None else {}
    if forward is not None:
        extra["forward"] = forward
    return engine.get_engine().invoke(
        args,
        cwd=cwd,
        actor=actor,
        capture=capture,
        text_input=text_input,
        pin_process_cwd=pin_process_cwd,
        timeout=timeout,
        env=env,
        hive_aware=hive_aware,
        no_work_markers=tuple(no_work_markers),
        **extra,
    )


def err_line(res) -> str:
    """The significant bd failure line, skipping leading informational advisory blocks —
    ``beadhive_bd_cli.err_line``."""
    return str(_cli().err_line(res))


# Keys a bd/Dolt JSON error payload puts the human-readable message under, most specific first.
_ERR_KEYS = ("error", "message", "msg", "detail", "details")


def _json_err_message(text: str) -> str:
    """The human message inside a JSON error payload in `text`, or '' if there isn't one.
    Tolerates the payload being wrapped in other output by scanning to the outermost braces."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return ""
    try:
        payload = _json.loads(text[start : end + 1])
    except _json.JSONDecodeError:
        return ""
    # Descend at most a few levels into nested payloads (`{"error": {"message": "…"}}`), taking
    # the first key that carries actual text. Iterative, so a hostile 2000-deep object cannot
    # blow the stack. A dict with no error-ish key at all ends the walk: better to fall back to
    # the raw first line than to invent a message.
    for _ in range(8):
        if not isinstance(payload, dict):
            return ""
        for key in _ERR_KEYS:
            if key in payload:
                value = payload[key]
                if isinstance(value, str) and value.strip():
                    return value.strip()
                payload = value
                break
        else:
            return ""
    return ""


def err_detail(res) -> str:
    """A human-actionable failure reason from a completed bd process.

    `err_line` returns the first non-empty line, which is right for bd's one-line `Error: …`
    headline and WRONG for the multi-line JSON object bd emits on a SQL failure: the first line
    is the bare `{`, so a real failure surfaced as `bulk copy from 'bh' failed (issues: {)` and
    told the operator nothing about why (bh-f8rdk). Prefers the JSON payload's own message, falls
    back to the first line carrying information (a structural bracket is not a message), and
    finally to the exit code — so a reason is never empty."""
    text = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    message = _json_err_message(text)
    if message:
        return message
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and stripped.strip("{}[],"):
            return stripped
    return f"exit {res.returncode}"


# ---- route-aware reads: the session port (bh-6jtufc) -----------------------------------------


class NotServed(Exception):  # noqa: N818 — a signal, not an error: "ask bd instead"
    """A bound :class:`SessionReads` declines one read; the ``bd`` subprocess route answers it.

    Raised when the session cannot give ``bd``'s exact answer: it lacks the capability, a flag
    has no API spelling (both decided before anything is sent), or the service withheld a
    setting the caller asked for (redacted by name) or did not return the whole answer (a
    settings page with more to come). It is never raised for a read that FAILED, so the ``bd``
    route is not a retry of a failed API read."""


class SessionReads(Protocol):
    """The port :func:`show` / :func:`child_rows` / :func:`children` / :func:`config_list` /
    :func:`config_get` consult before spawning ``bd``.

    Implemented above this module (``beadhive.beads_routing.SessionBeadReads`` over one open
    ``BeadsSession``) and bound with :func:`serving_reads` by a seam that ALREADY holds an open
    session for the hive — so a bound read costs no session open, and this module never imports
    ``beads_routing`` (``beads_routing`` sits above it). Each method answers exactly as the ``bd``
    route would (``None`` on a failed read) or raises :class:`NotServed`."""

    def show(self, bead: str) -> dict | None: ...

    def child_rows(
        self, parent: str, extra: Sequence[str], *, include_closed: bool
    ) -> list[dict] | None: ...

    def config_list(self, prefix: str) -> dict | None: ...

    def config_get(self, key: str) -> dict | None: ...


#: ``(realpath of the hive's main checkout, binding thread's ident, reader)`` triples, innermost
#: last. A ContextVar alone would leak a binding into every context copied from this one
#: (``contextvars.copy_context().run``, asyncio tasks, ``asyncio.to_thread``), so a worker thread
#: could share the one open session concurrently; :func:`bound_reads` therefore also requires the
#: thread that bound it. Any other thread reads through ``bd`` as before.
_SESSION_READS: contextvars.ContextVar[tuple[tuple[str, int, SessionReads], ...]] = (
    contextvars.ContextVar("bh_bd_session_reads", default=())
)


def _dir_key(path: Any) -> str:
    return os.path.realpath(os.fspath(path))


@contextlib.contextmanager
def serving_reads(main: Any, reads: SessionReads) -> Iterator[SessionReads]:
    """Serve this module's bead and config reads for the hive at ``main`` from ``reads`` until
    the block exits. Only a read whose ``cwd`` IS ``main`` (after ``realpath``) is served: a
    worktree path, another hive or HQ keeps the ``bd`` route — and only on the thread that
    entered this block (see :data:`_SESSION_READS`)."""
    binding = (_dir_key(main), threading.get_ident(), reads)
    token = _SESSION_READS.set((*_SESSION_READS.get(), binding))
    try:
        yield reads
    finally:
        _SESSION_READS.reset(token)


def bound_reads(cwd: Any) -> SessionReads | None:
    """The reader bound for ``cwd``'s hive by :func:`serving_reads`, or ``None`` (no session is
    open for it in this context and thread: every read takes the ``bd`` route)."""
    bound = _SESSION_READS.get()
    if not bound or cwd is None:
        return None
    key, thread = _dir_key(cwd), threading.get_ident()
    for main, owner, reads in reversed(bound):
        if main == key and owner == thread:
            return reads
    return None


# ---- route-aware shell writes: the session port (bh-tue9d1) ---------------------------------


@dataclasses.dataclass(frozen=True)
class WriteResult:
    """What a session-served write answers in the shape callers already read from a ``bd``
    process: ``returncode`` (0 done, 1 refused or outcome unknown), ``stdout`` and ``stderr``."""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


class SessionWrites(Protocol):
    """The write port :func:`routes` consults before shaping a ``bd`` argv.

    Implemented above this module (``beadhive.beads_routing.SessionBeadWrites`` over one open
    ``BeadsSession``, every call going through the operation matrix) and bound with
    :func:`serving_writes` by a seam that ALREADY holds an open session, exactly as
    :class:`SessionReads`. Each method returns a :class:`WriteResult` or raises
    :class:`NotServed` BEFORE sending anything (no capability, no actor to attribute the write
    to): the caller then runs the CLI route. A write that was sent and failed or came back
    unknown is a nonzero :class:`WriteResult` and is NEVER replayed through ``bd``."""

    def add_label(self, bead: str, label: str, *, actor: str) -> WriteResult: ...

    def remove_label(self, bead: str, label: str, *, actor: str) -> WriteResult: ...

    def comment_add(self, bead: str, body: str, *, author: str, actor: str) -> WriteResult: ...

    def dependency_add(
        self, source: str, target: str, type_: str, *, actor: str
    ) -> WriteResult: ...

    def dependency_remove(self, source: str, target: str, *, actor: str) -> WriteResult: ...

    def set_metadata_document(
        self, bead: str, key: str, document: Any, *, actor: str
    ) -> WriteResult: ...


_SESSION_WRITES: contextvars.ContextVar[tuple[tuple[str, int, SessionWrites], ...]] = (
    contextvars.ContextVar("bh_bd_session_writes", default=())
)


@contextlib.contextmanager
def serving_writes(main: Any, writes: SessionWrites) -> Iterator[SessionWrites]:
    """Serve :func:`routes`' api-ready writes for the hive at ``main`` from ``writes`` until the
    block exits — same scoping as :func:`serving_reads`: only a route whose ``cwd`` IS ``main``
    (after ``realpath``), and only on the thread that entered the block."""
    binding = (_dir_key(main), threading.get_ident(), writes)
    token = _SESSION_WRITES.set((*_SESSION_WRITES.get(), binding))
    try:
        yield writes
    finally:
        _SESSION_WRITES.reset(token)


def bound_writes(cwd: Any) -> SessionWrites | None:
    """The writer bound for ``cwd``'s hive by :func:`serving_writes`, or ``None``."""
    bound = _SESSION_WRITES.get()
    if not bound or cwd is None:
        return None
    key, thread = _dir_key(cwd), threading.get_ident()
    for main, owner, writes in reversed(bound):
        if main == key and owner == thread:
            return writes
    return None


class SessionFirstRoutes:
    """``CliRoutes`` whose api-ready write routes try the bound session first.

    The session is tried once, and only to decide BEFORE sending: a :class:`NotServed` selects
    the CLI route for that one write; anything the session answered (done, refused, outcome
    unknown) is the answer. Every other attribute is the wrapped ``CliRoutes``'."""

    def __init__(self, inner: Any, writes: SessionWrites) -> None:
        self._inner = inner
        self._writes = writes

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def issue_add_label(self, bead: str, label: str, *, actor: str = "") -> Any:
        try:
            return self._writes.add_label(bead, label, actor=actor)
        except NotServed:
            return self._inner.issue_add_label(bead, label, actor=actor)

    def issue_remove_label(
        self, bead: str, label: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        try:
            return self._writes.remove_label(bead, label, actor=actor)
        except NotServed:
            return self._inner.issue_remove_label(bead, label, actor=actor, capture=capture)

    def comment_add(self, bead: str, body: str, *, actor: str = "") -> Any:
        try:
            return self._writes.comment_add(bead, body, author=actor, actor=actor)
        except NotServed:
            return self._inner.comment_add(bead, body, actor=actor)

    def comment_add_authored(self, bead: str, body: str, *, author: str, actor: str = "") -> Any:
        try:
            return self._writes.comment_add(bead, body, author=author, actor=actor)
        except NotServed:
            return self._inner.comment_add_authored(bead, body, author=author, actor=actor)

    def dependency_add(
        self, source: str, target: str, type_: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        try:
            return self._writes.dependency_add(source, target, type_, actor=actor)
        except NotServed:
            return self._inner.dependency_add(source, target, type_, actor=actor, capture=capture)

    def dependency_remove(
        self, source: str, target: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        try:
            return self._writes.dependency_remove(source, target, actor=actor)
        except NotServed:
            return self._inner.dependency_remove(source, target, actor=actor, capture=capture)

    def issue_set_metadata_document(
        self,
        bead: str,
        key: str,
        document: Any,
        *,
        actor: str = "",
        capture: bool = True,
    ) -> Any:
        try:
            return self._writes.set_metadata_document(bead, key, document, actor=actor)
        except NotServed:
            return self._inner.issue_set_metadata_document(
                bead, key, document, actor=actor, capture=capture
            )


def wrap_routes(inner: Any, cwd: Any) -> Any:
    """``inner`` (a ``CliRoutes`` for ``cwd``), session-first when writes are bound for it."""
    writes = bound_writes(cwd)
    return inner if writes is None else SessionFirstRoutes(inner, writes)


def show(bead, cwd, *, strict=False):
    """The bead's JSON object, or None — the ``bd show`` read route
    (``beadhive_bd_cli.reads.show``) over this module's :func:`json`, or the hive's open Beads
    session when one is bound for ``cwd`` (:func:`serving_reads`, bh-6jtufc).

    `strict=True` — or being anywhere inside :func:`strict_reads` — raises `BinaryMissing` when bd
    itself is absent, rather than returning the None that a caller cannot tell from "no such bead"
    (bh-8x452). A session-served read needs no binary, so it cannot raise that."""
    reads = bound_reads(cwd)
    if reads is not None:
        with contextlib.suppress(NotServed):
            return reads.show(str(bead))
    return _cli().reads.show(sys.modules[__name__], bead, cwd, strict=strict)


def config_list(cwd, *, prefix: str = "") -> dict | None:
    """The hive's stored config rows as a flat ``key -> value`` map (``bd config list --json``),
    narrowed to keys starting with ``prefix``; ``None`` when unreadable. Served by the bound
    session (``config.list``) when one is open for ``cwd`` and none of the rows asked for is
    redacted by the service, else by ``bd``."""
    reads = bound_reads(cwd)
    if reads is not None:
        with contextlib.suppress(NotServed):
            return reads.config_list(prefix)
    rows = routes(cwd).config_list()
    if not isinstance(rows, dict):
        return None
    return {k: v for k, v in rows.items() if str(k).startswith(prefix)} if prefix else rows


def config_get(key: str, cwd) -> dict | None:
    """One stored config row (``bd config get <key> --json``), or ``None`` when unreadable —
    served by the bound session (``config.get``) unless the service redacts ``key``."""
    reads = bound_reads(cwd)
    if reads is not None:
        with contextlib.suppress(NotServed):
            return reads.config_get(key)
    return routes(cwd).config_get(key)


def state(bead, dim, cwd) -> str:
    """Current value of a state dimension via `bd state <bead> <dim>` ('' if unset) —
    ``beadhive_bd_cli.reads.state``."""
    return str(_cli().reads.state(sys.modules[__name__], bead, dim, cwd))


def states_for(ids, dim, cwd) -> dict[str, str]:
    """State ``dim`` for every requested id via one exact-id brief-list read.

    The returned mapping keeps first-request order; duplicate ids intentionally collapse to one
    key, while missing rows, blank ids, read failures, and unset dimensions remain exactly ``''``
    to match :func:`state`. ``bd list --brief`` retains ``labels`` completely, and labels are the
    only projection consumed here, so the projection rule "absence is request metadata, never a
    fact" is NOT engaged for this label-only lookup.
    """
    requested = list(dict.fromkeys(str(bead_id) for bead_id in ids))
    values = {bead_id: "" for bead_id in requested}
    query_ids = [bead_id for bead_id in requested if bead_id]
    if not query_ids:
        return values

    reads = bound_reads(cwd)
    served = getattr(reads, "states_for", None)
    if served is not None:  # an open 1.4 session: ``batchGet``, else NotServed and ``bd`` answers
        with contextlib.suppress(NotServed):
            return served(requested, dim)

    rows = json(
        [
            "list",
            "--id",
            ",".join(query_ids),
            "--all",
            "--include-infra",
            "--limit",
            "0",
            "--brief",
        ],
        cwd,
    )
    if not isinstance(rows, list):
        return values

    prefix = f"{dim}:"
    for row in rows:
        if not isinstance(row, dict):
            continue
        bead_id = str(row.get("id") or "")
        if bead_id not in values:
            continue
        for label in row.get("labels") or []:
            if str(label).startswith(prefix):
                values[bead_id] = str(label)[len(prefix) :]
                break
    return values


def store_prefix(cwd) -> str:
    """The issue prefix the STORE at *cwd* declares for itself, or "" when there is no store.

    Read from `bd config list --json`'s `issue_prefix`, which is stored IN the database — so a
    clone that brought a `refs/dolt/data` store down with it can be asked what its beads are
    actually called, instead of that being inferred from the directory name (bh-ezrq9).

    "" covers every "cannot answer" case identically — no store, an unreachable one, an
    unparseable reply — because every one of them means the same thing to the caller: fall back
    to deriving. This must never RAISE: it runs inside onboard's preflight, where a probe that
    threw would turn "this repo has no beads yet", the ordinary case, into a failed onboard.

    Note the key spelling. `bd config get issue-prefix` (hyphen) answers "(not set)" even on a
    store whose prefix is set; the live key is `issue_prefix` (underscore). Reading the JSON map
    sidesteps having to know that, and sidesteps parsing "(not set)" out of prose.
    """
    data = json(["config", "list"], cwd)
    if not isinstance(data, dict):
        return ""
    return str(data.get("issue_prefix") or "").strip()


#: The store's own settings file, the one bd resolves `sync.remote` (and friends) from.
_CONFIG_YAML_REL = Path(".beads") / "config.yaml"


def config_yaml(cwd) -> dict:
    """`<cwd>/.beads/config.yaml` as a dict, or {} when absent/unreadable/not a mapping.

    A PURE FILE OP, no subprocess — the discipline `store_locator` already keeps for metadata,
    applied to the settings bd persists in a plain YAML file. `bd config get <key> --json`
    answers the same question through a ~250 ms process start (bh-i6e5g measured 15 of them at
    7.0 s for ONE key; reading all 15 files with `yaml.safe_load` measured 44 ms).

    Only for keys bd stores IN this file. `issue_prefix` lives in the dolt `config` TABLE and is
    NOT here — that one still needs :func:`store_prefix`."""
    import yaml  # lazy: a plain `bd` passthrough shouldn't pay the yaml import

    try:
        data = yaml.safe_load(Path(cwd).joinpath(_CONFIG_YAML_REL).read_text())
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def sync_remote(cwd) -> str:
    """The Dolt sync remote wired for the store at *cwd*, or "" when none is.

    Read off `.beads/config.yaml` (see :func:`config_yaml`). bd writes the key FLAT
    (`sync.remote: "git+ssh://…"`); the nested `sync: {remote: …}` spelling is accepted too so a
    hand-edited file reads the same way bd's own dotted-key lookup would."""
    data = config_yaml(cwd)
    value = data.get("sync.remote")
    if value is None and isinstance(data.get("sync"), dict):
        value = data["sync"].get("remote")
    return str(value or "").strip()


def beads_role(cwd) -> str | None:
    """`beads.role` for the hive at *cwd* — "" when unset, None when it cannot be read.

    Git-config-backed (bd's own `config get beads.role` reports `"location": "git config"`), so
    this asks git directly: one 6 ms `git` spawn instead of a ~470 ms `bd` one (bh-i6e5g).

    THE SCOPING IS THE WHOLE POINT (bh-s08me): the child gets BOTH `-C <cwd>` and its real
    process cwd pinned to *cwd*, which is what `bd.run(pin_process_cwd=True)` does and what
    `bd -C <path>` alone does NOT — under `-C` alone every hive but the one the runner happens
    to sit in reports the RUNNER's value. None (not "") when git could not answer AT ALL —
    exit 1 is git's "no such key" (so: unset, reportable drift), while 127/other is a git that
    did not run, which is not a fact about the hive and must not be reported as one."""
    res = _run(
        ["git", "-C", str(cwd), "config", "--get", "beads.role"],
        cwd=str(cwd),
        check=False,
        capture=True,
    )
    if res.returncode == 0:
        return (res.stdout or "").strip()
    return "" if res.returncode == 1 else None


def triplet_label_args(cwd) -> list[str]:
    """`-l provider:…,org:…,repo:…` for `cwd`'s managed identity, or [] outside one.

    Typer-free core: the identity-triplet labels `ws bd create` auto-applies, shared with
    the future MCP entrypoint so both build the same label set."""
    ident = workspace_identity(cwd)
    if ident is None:
        return []
    provider, org, repo = ident
    return ["-l", f"provider:{provider},org:{org},repo:{repo}"]


class BinaryMissing(RuntimeError):
    """The bd binary itself is absent — raised only for STRICT callers.

    Exists because the None-on-error contract is ambiguous in exactly one way that matters:
    None means "no such bead" to most callers, so an absent binary reads as a fact about the
    operator's data. On the CLI a narrated warning is enough (the operator sees the truth one
    line above the falsehood). On a STRUCTURED surface it is not: `bh mcp serve` hands the agent
    the return value and writes the narration to the server's stderr, which the agent never
    reads — so an agent got `null`, i.e. "bead not found" (bh-8x452). Those callers become strict
    — `strict=True` at the call, or any read made inside :func:`strict_reads` — and get this
    instead."""


#: Strict bd reads for the CURRENT context, set by :func:`strict_reads`. A ContextVar rather than
#: another parameter because the callers that need strictness are SURFACES, not call sites: an MCP
#: resource reaches bd through `triage.intake_payload` / `work_show.show_payload` /
#: `work.schedule_payload` / `worktree.status_rows`, none of which take a `strict=` flag, so
#: per-call plumbing made strict exactly the five resources someone remembered to plumb and left
#: five more returning a plausible empty result (bh-fzh4h). Scoping it to the surface makes
#: strictness a property of "who is going to read this answer", which is what it always was.
_STRICT_READS: contextvars.ContextVar[bool] = contextvars.ContextVar("bh_bd_strict_reads")


@contextlib.contextmanager
def strict_reads():
    """Make every bd read in this context strict, however indirectly it is reached.

    Inside the block `json()` — and so `show()`, and so every helper layered on them, at any call
    depth — raises :class:`BinaryMissing` for an absent binary instead of returning the None its
    caller cannot tell from "no such bead". Wrap a whole STRUCTURED surface in it (`bh mcp serve`
    wraps its resource handlers) so an indirect read cannot quietly reintroduce the null shape,
    including in a resource written later.

    ContextVar-scoped: safe under concurrency (each task/thread sees its own value) and the
    previous value is restored on exit. It does NOT change what a SUCCESSFUL read returns, and it
    does NOT promote an ordinary bd failure (bd ran, exited non-zero) to an exception — only the
    absent-binary case, which is never an answer about the data.
    """
    token = _STRICT_READS.set(True)
    try:
        yield
    finally:
        _STRICT_READS.reset(token)


#: The reads :func:`reading_ahead` started and :func:`json` has not taken: ``(args, cwd, answer)``.
_AHEAD: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "bh_bd_read_ahead", default=None
)


#: How long an ending block waits for its killed read: only a grandchild still holding the pipes
#: could use it up, and the thread does not keep the process alive.
_STOP_SECONDS = 1.0


@contextlib.contextmanager
def reading_ahead(args, cwd) -> Iterator[None]:
    """Run ``bd <args> --json`` on a thread while the block does something else (bh-1a2rcn). The
    first :func:`json` of the same ``args`` and ``cwd`` in the block takes its result instead of
    running ``bd`` again, and narrates a failure or raises there, as if it had run it itself. A
    captured run prints nothing, so no message moves. Use it for a read only, one whose answer the
    block cannot change: a child still running when the block ends, interrupted or raising before
    the read was taken, is killed (bh-lx768n)."""
    outcome: dict[str, Any] = {}

    def read() -> None:
        try:
            outcome["result"] = run([*args, "--json"], cwd, capture=True)
        except BaseException as exc:  # noqa: BLE001 - raised again where the read is taken
            outcome["error"] = exc

    stoppable = _runmod.Stoppable()
    context = contextvars.copy_context()
    context.run(_runmod.STOPPABLE.set, stoppable)
    thread = threading.Thread(target=context.run, args=(read,), daemon=True)

    def answer():
        thread.join()
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]

    token = _AHEAD.set([(list(args), str(cwd), answer)])
    try:
        thread.start()
        yield
    finally:
        _AHEAD.reset(token)
        stoppable.stop()
        if thread.ident is not None:  # started
            thread.join(_STOP_SECONDS)


def _take_ahead(args, cwd):
    """The pending answer of :func:`reading_ahead` for this read, once; else ``None``."""
    pending = _AHEAD.get()
    for index, (wanted, where, answer) in enumerate(pending or ()):
        if wanted == list(args) and where == str(cwd):
            del pending[index]
            return answer
    return None


def json(args, cwd, *, strict=False, pin_process_cwd=False):
    """Run ``bd -C <cwd> <args> --json`` and return the parsed dict/list, or None on error.

    Appends ``--json`` itself — callers pass args WITHOUT ``--json``. Returns None when the
    process exits non-zero or the output is not valid JSON (matches the None-on-failure contract
    the work/triage/plan layers rely on). Routed through `run()` (so through the Engine seam too)
    — same resulting command as before, just no longer a separate direct `_run` call.

    A MISSING bd still returns None (callers must keep working — `bh doctor`'s whole job is
    reporting on a broken seat), but it SAYS SO first, once per process. None means "no such
    bead" to most callers, so an un-narrated absence became `✗ no such bead: <id>` — a confident,
    false statement about the operator's data, and the same manufactured-finding class bh-7m2h9
    was filed about.

    `strict=True` — or ANY call made inside :func:`strict_reads` — raises `BinaryMissing` for that
    one case instead, for callers whose consumer cannot see the narration; see that exception's
    docstring.

    `pin_process_cwd=True` (bh-s08me): forwarded to `run()` for a GIT-CONFIG-backed key that
    `-C` alone does not scope — see `Engine.passthrough`'s docstring."""
    ahead = None if pin_process_cwd else _take_ahead(args, cwd)
    if ahead is not None:
        res = ahead()
    else:
        res = run(args + ["--json"], cwd, capture=True, pin_process_cwd=pin_process_cwd)
    if res.returncode != 0:
        failed_read(res, cwd, strict=strict)
        return None
    try:
        return _json.loads(res.stdout or "null")
    except _json.JSONDecodeError:
        return None


def failed_read(res, cwd, *, strict=False) -> None:
    """What a read that exited non-zero owes its caller before it answers None: inside
    :func:`strict_reads` (or with `strict`) an absent bd raises :class:`BinaryMissing`, otherwise
    it is narrated. An ordinary bd failure does neither. `json` calls this, and so does a package
    route that reads :func:`run`'s result itself (bh-ya4lu5)."""
    if (strict or _STRICT_READS.get(False)) and (binary := _runmod.missing_binary(res)):
        raise BinaryMissing(_missing_binary_message(binary, narrating=False))
    _warn_missing_binary(res, cwd)


#: Narrate an absent binary once per (binary, HIVE) — see `_warn_missing_binary` for why the hive
#: is in the key and why it is not narrowed further.
_MISSING_BINARY_WARNED: set[tuple[str, str]] = set()


def _missing_binary_message(binary: str, *, narrating: bool) -> str:
    """The ONE statement of "this binary is absent", for both ways bh reports it.

    bh reports the same fact through two channels on purpose, and bh-fzh4h asked that they be
    converged rather than left to drift: `_warn_missing_binary` narrates to stderr for a human
    watching a CLI run, and `BinaryMissing` is raised to a strict caller whose consumer — an MCP
    client, a subprocess reading JSON — never sees stderr. The CHANNEL differs because the
    audience does; the claim, the reason it matters and the remedy are built HERE once, so a fix
    to the wording lands in both. `narrating` picks only the plural voice the stderr line can use,
    since it prefixes the output the human is about to read; the raised message speaks about the
    single failed lookup it is attached to.
    """
    subject = "every bead read below is" if narrating else "this is"
    return (
        f"`{binary}` is not on PATH — {subject} a FAILED LOOKUP, not an answer about your data. "
        f"Install it, or add its directory to PATH "
        f"(`{config.BINARY_ALIAS} doctor --section warnings` names the remedy)."
    )


def _warn_missing_binary(res, cwd=None) -> None:
    """Say plainly that the binary is absent, so the caller's own "not found" message cannot be
    read as a fact about the data.

    GRANULARITY, decided on the record (bh-8x452). Keyed on `(binary, hive)`, not on the binary
    alone. A fleet-wide sweep — `bh doctor`, `bh hive survey`, any `-a` fan-out — reads bd once per
    hive, and a binary-only key narrated for the FIRST hive and then went silent, so an operator
    read 40 empty hives with one warning above them all.

    Deliberately NOT narrower than that. Within one hive the narration stays once, because a verb
    that reads bd twenty times would otherwise print twenty copies of the same sentence, and the
    per-verb reset the bead floated buys nothing a per-hive key does not: a CLI process is one
    verb. The long-lived processes the bead worried about — `bh mcp serve`, localloop — no longer
    DEPEND on this channel at all: every MCP resource and tool reads bd inside
    :func:`strict_reads`, so their caller gets `BinaryMissing` in band, on every call, forever.
    stderr is the human's channel and this is the human's cadence; the structured surface has its
    own."""
    binary = _runmod.missing_binary(res)
    key = (binary, str(cwd or ""))
    if not binary or key in _MISSING_BINARY_WARNED:
        return
    _MISSING_BINARY_WARNED.add(key)
    typer.echo(f"✗ {_missing_binary_message(binary, narrating=True)}", err=True)


def child_rows(parent, cwd, extra=None, *, include_closed=False):
    """Rows selected by ``bd list --parent`` without imposing parent-edge membership; ``None`` on
    a read failure — ``beadhive_bd_cli.reads.child_rows`` (see its docstring for the two
    consumers and the load-bearing ``--all`` / ``--limit 0``), or the bound session's
    ``work.issue.list`` (:func:`serving_reads`)."""
    reads = bound_reads(cwd)
    if reads is not None:
        with contextlib.suppress(NotServed):
            return reads.child_rows(str(parent), list(extra or []), include_closed=include_closed)
    return _cli().reads.child_rows(
        sys.modules[__name__], parent, cwd, extra, include_closed=include_closed
    )


def children(epic, cwd, extra=None, *, include_closed=False):
    """`bd list --parent <epic>` narrowed to rows that are ACTUALLY children by the parent EDGE
    (bh-89mrf); ``None`` on a read failure — ``beadhive_bd_cli.reads.children``, over the bound
    session's rows when one is open for ``cwd``."""
    if bound_reads(cwd) is None:
        return _cli().reads.children(
            sys.modules[__name__], epic, cwd, extra, include_closed=include_closed
        )
    rows = child_rows(epic, cwd, extra, include_closed=include_closed)
    if not isinstance(rows, list):
        return None
    return [r for r in rows if _cli().reads.has_parent_edge(r, str(epic))]


def _is_help(args) -> bool:
    """True when `args` asks for help/usage — the label gate must not block `--help`."""
    return any(a in ("-h", "--help") for a in args)


def _user_labels(create_args) -> list[str]:
    """The labels a `bd create` invocation passes via `-l`/`--label` (comma-separated),
    flattened — the caller's half of the new bead's label set the write gate validates."""
    labels: list[str] = []
    grab_next = False
    for arg in create_args:
        if grab_next:
            labels.extend(v for v in arg.split(",") if v)
            grab_next = False
        elif arg in ("-l", "--label"):
            grab_next = True
        elif arg.startswith("--label="):
            labels.extend(v for v in arg[len("--label=") :].split(",") if v)
    return labels


def new_bead_problems(cfg, ident, user_labels, iid="") -> list[str]:
    """Label problems for the ONE bead a create/import is about to write — the identity
    triplet auto-applied plus the caller's labels, validated in isolation via
    `validate.bead_violations`. NOT the hive's whole DB: pre-existing label debt must never
    block an unrelated write (the anti-deadlock rationale in bead_violations' docstring).
    Returns [] when `cwd` is outside a managed/registered hive — there is no registry
    identity to validate the new bead against."""
    if ident is None:
        return []
    entry = registry.find_entry(cfg, *ident)
    if entry is None:
        return []
    provider, org, repo = ident
    labels = [f"provider:{provider}", f"org:{org}", f"repo:{repo}", *(user_labels or [])]
    return validate.bead_violations(cfg, iid or f"{entry['prefix']}-new", labels)


def create(create_args, cwd) -> tuple[int, str]:
    """Run `bd create` for `cwd`'s hive with its identity triplet appended. Typer-free core.

    Returns `(exit_code, error)`: when the NEW bead's own labels (identity triplet + `-l`
    labels) have violations, returns `(1, msg)` listing that bead's problems and runs
    nothing; otherwise `(bd's exit code, "")`. The gate is per-bead — pre-existing label
    debt elsewhere in the hive never blocks an unrelated create. Callers render `error`.
    `--help`/`-h` always falls through — usage should print even with label violations.

    THE WRITER FENCE IS HERE TOO (bh-phghi). This is the one core every create path shares —
    `bh bd create`, `bh bd create --json` and the MCP `bd_create` tool — so the fence is decided
    on the args this bead is ACTUALLY created with. Gating only the outer argv let
    `create --json <file>` through as a parentless "intake" create while its payload carried
    `parent`, and the MCP tool reached bd with no gate at all."""
    if not _is_help(create_args):
        refusal = guard.bd_write_refusal(["create", *create_args], cwd)
        if refusal:
            return 1, refusal.removeprefix("✗ ")
        problems = new_bead_problems(
            config.load(), workspace_identity(cwd), _user_labels(create_args)
        )
        if problems:
            return 1, (
                "new bead has label violations — fix its labels (vocabulary: "
                f"'{config.BINARY_ALIAS} label validate'): " + "; ".join(problems)
            )
    extra = triplet_label_args(cwd)
    return _rc_error(
        run(
            ["create", *create_args, *extra],
            cwd,
            hive_aware=False,
            pin_process_cwd=True,
            forward=True,
        )
    )


def _rc_error(res) -> tuple[int, str]:
    """`(exit code, error)` for a bd WRITE, naming an absent binary instead of leaving a bare 127.

    The read path got this in bh-fzh4h (`strict_reads` → `BinaryMissing`); the write path kept
    reporting only the number. `create_items` renders per-item failures, so over MCP an uninstalled
    bd reached the agent as ``bd_create failed for: #0 'my bead': bd exit 127`` — a statement about
    THAT ITEM, which sends the agent to inspect a bead that is fine. Same class as the null read
    (bh-8x452): the exit code is a failed invocation, not a fact about the request.

    Only the tagged case is translated (`run.missing_binary`, never the number alone — a child may
    exit 127 by choice); every other non-zero keeps the empty `error` its callers already render."""
    if binary := _runmod.missing_binary(res):
        return res.returncode, _missing_binary_message(binary, narrating=False)
    return res.returncode, ""


# ---- whole-payload create (the shell-free transport) ------------------------------------
#
# One bead-shaped dict — the schema the `bd_create` MCP tool takes — is the unit BOTH shell-free
# transports carry: the MCP tool hands it over as a JSON value, and `bh bd create --json` reads it
# from a file or stdin. Shared here so the two cannot drift into two schemas.
#
# WHY THIS EXISTS (2026-08-16). Bead prose is markdown, and markdown marks identifiers with
# backticks. Passed as a double-quoted shell argument, a backtick is COMMAND SUBSTITUTION: bash
# ran the spans before `bh` was ever exec'd and `just push` + `just bump` executed against this
# repo; `just release` — publish to PyPI, recoverable only by yank — was a code span in the same
# argument and did not run only because bash pairs backticks POSITIONALLY (1<->2, 3<->4), so which
# spans fire drifts out of phase with what the author wrote. bh cannot detect this: substitution
# happens before the process starts, so bh receives the *result*. The only fix is a transport where
# prose never becomes a shell token.

#: Fields of one bead item, mapped to the `bd create` flag that carries them. `title` is the
#: positional and is handled separately; `labels`/`deps` are lists and joined on `,`.
_ITEM_FLAGS = {
    "type": "--type",
    "priority": "-p",
    "description": "-d",
    "acceptance": "--acceptance",
    "design": "--design",
    "parent": "--parent",
}


def create_args_from_item(item: dict) -> list[str]:
    """Translate one structured bead item into `bd create` positional/flag args.

    Mirrors the flag taxonomy `beadhive_bd_cli.CliMoleculeFiler` uses. The identity triplet is NOT
    added here — `create` appends it, so both transports inherit the same triplet + label gate.
    Values go into an argv LIST, which `run` passes to `subprocess` without a shell, so no
    character in the prose is ever interpreted. Assumes `title` is present (`create_items` checks
    first)."""
    args: list[str] = [str(item["title"]).strip()]
    for field, flag in _ITEM_FLAGS.items():
        value = item.get(field)
        if value not in (None, ""):
            args += [flag, str(value)]
    if labels := (item.get("labels") or []):
        args += ["-l", ",".join(str(label) for label in labels)]
    if deps := (item.get("deps") or []):
        args += ["--deps", ",".join(str(dep) for dep in deps)]
    return args


def create_items(items, cwd) -> tuple[list[str], list[str]]:
    """Create every structured item in `items`, one `create` call each.

    Returns `(created titles, failure messages)`. Each item is gated on ITS OWN labels by
    `create`, so a bad item is refused by itself; the loop runs to the end and reports every
    failure rather than stopping at the first, so a caller sees the whole picture in one pass."""
    created: list[str] = []
    failures: list[str] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            failures.append(f"#{idx}: expected a JSON object, got {type(item).__name__}")
            continue
        if not str(item.get("title") or "").strip():
            failures.append(f"#{idx}: missing 'title'")
            continue
        code, error = create(create_args_from_item(item), cwd)
        if code != 0:
            failures.append(f"#{idx} {item['title']!r}: {error or f'bd exit {code}'}")
        else:
            created.append(str(item["title"]))
    return created, failures


def create_json(source, cwd) -> tuple[int, str]:
    """`bh bd create --json <path>|-` — create beads from a whole-payload JSON document.

    `source` is a file path or `-` for stdin. The document is one bead object or a LIST of them,
    each taking the `bd_create` MCP schema: `{title (required), type, priority, description,
    acceptance, design, parent, labels[], deps[]}`. Returns `(exit_code, error)` like `create`,
    whose triplet injection and per-bead label gate it goes through unchanged.

    Partial success is reported, not hidden: if item 3 of 5 fails, the first two are already
    created and the error names which items failed."""
    try:
        if source == "-":
            text = sys.stdin.read()
        else:
            path = Path(source)
            text = (path if path.is_absolute() else Path(cwd or ".") / path).read_text()
    except OSError as exc:
        return 1, f"cannot read --json payload {source!r}: {exc}"
    try:
        payload = _json.loads(text)
    except ValueError as exc:
        return 1, f"--json payload {source!r} is not valid JSON: {exc}"
    items = payload if isinstance(payload, list) else [payload]
    if not items:
        return 1, f"--json payload {source!r} is empty — nothing to create"
    created, failures = create_items(items, cwd)
    if failures:
        made = f" (created {len(created)} of {len(items)})" if created else ""
        return 1, f"--json create failed for: {'; '.join(failures)}{made}"
    for title in created:
        typer.echo(f"✓ created {title}")
    return 0, ""


def _split_json_flag(create_args) -> tuple[str, list[str]]:
    """Pull `--json <src>` / `--json=<src>` out of `create_args`.

    Returns `(source, leftover args)`; `source` is `""` when the flag is absent. The leftover is
    what makes `--json` refuse to be *combined* with per-field flags rather than silently picking
    a precedence — the payload is the whole bead or it is not the input."""
    rest: list[str] = []
    source = ""
    args = list(create_args)
    while args:
        arg = args.pop(0)
        if arg == "--json":
            source = args.pop(0) if args else ""
        elif arg.startswith("--json="):
            source = arg[len("--json=") :]
        else:
            rest.append(arg)
    return source, rest


def _create(create_args, cwd):
    """CLI wrapper over `create`: echo the violation error to stderr, return the exit code.

    Routes `--json <path>|-` to `create_json` — the shell-free transport. It is an EITHER/OR with
    the flag path, not a default: combining it with per-field flags is refused rather than
    resolved by precedence, because a half-payload/half-flags create is exactly the inconsistent
    transport that produced this bead."""
    if not _is_help(create_args) and any(
        a == "--json" or a.startswith("--json=") for a in create_args
    ):
        source, rest = _split_json_flag(create_args)
        if not source:
            code, error = 1, "--json needs a payload: a file path, or '-' to read stdin"
        elif rest:
            code, error = (
                1,
                (
                    "--json carries the WHOLE bead and cannot be combined with per-field flags "
                    f"({' '.join(rest)}) — move those fields into the payload"
                ),
            )
        else:
            code, error = create_json(source, cwd)
        if error:
            typer.echo(f"✗ {error}", err=True)
        return code
    code, error = create(create_args, cwd)
    if error:
        typer.echo(f"✗ {error}", err=True)
    return code


def augment_labels(records: list[dict], ident: tuple[str, str, str]) -> list[dict]:
    """Merge the identity triplet into each record's ``labels`` (dedup, order-stable).

    Typer-free core, shared idempotency: appends ``provider:``/``org:``/``repo:`` only when
    absent, so re-importing an already-triplet-tagged record is a no-op on labels."""
    provider, org, repo = ident
    triplet = [f"provider:{provider}", f"org:{org}", f"repo:{repo}"]
    out = []
    for rec in records:
        labels = list(rec.get("labels") or [])
        for tag in triplet:
            if tag not in labels:
                labels.append(tag)
        out.append({**rec, "labels": labels})
    return out


def import_labeled(import_args, cwd) -> tuple[int, str]:
    """Run `bd import` for `cwd`'s hive with its identity triplet merged into every record.

    `bd import` is a raw upsert and, unlike `create`, does NOT inject the triplet — so a backfill
    JSONL would land registry-invalid. This reads the source (a file path, or ``-``/none = stdin),
    augments each record's labels, and imports the augmented copy. Idempotent by ``external_ref``.
    Each augmented record is gated on ITS OWN labels (`new_bead_problems`) — a bad record is
    refused with its problems listed; pre-existing label debt in the hive never blocks the
    import. Returns `(exit_code, error)` like `create`; callers render `error`. `--help`/`-h`
    always falls through to plain `bd import --help` — usage should print even with label
    violations, and without touching stdin/the identity triplet."""
    if _is_help(import_args):
        return (
            run(
                ["import", *import_args],
                cwd,
                hive_aware=False,
                pin_process_cwd=True,
            ).returncode,
            "",
        )
    ident = workspace_identity(cwd)
    if ident is None:
        return 1, "not inside a managed hive — cannot resolve the identity triplet for import."
    flags = [a for a in import_args if a.startswith("-") and a != "-"]
    srcs = [a for a in import_args if not a.startswith("-")]
    src = srcs[-1] if srcs else "-"
    try:
        if src == "-":
            text = sys.stdin.read()
        else:
            p = Path(src)
            base = Path(cwd) if cwd else Path.cwd()
            text = (p if p.is_absolute() else base / src).read_text()
    except OSError as e:
        return 1, f"cannot read import source {src!r}: {e}"
    try:
        records = [_json.loads(ln) for ln in text.splitlines() if ln.strip()]
    except _json.JSONDecodeError as e:
        return 1, f"invalid JSONL in {src!r}: {e}"
    augmented = augment_labels(records, ident)
    cfg = config.load()
    problems = []
    for rec in augmented:
        problems.extend(new_bead_problems(cfg, ident, rec.get("labels"), iid=rec.get("id", "")))
    if problems:
        return 1, "import would write beads with label violations: " + "; ".join(problems)
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
        tf.write("\n".join(_json.dumps(r) for r in augmented) + "\n")
        tmp = tf.name
    from . import engine  # lazy: engine imports bd, so keep the cycle import-safe

    try:
        result = engine.get_engine(cfg).import_jsonl(cwd, [*flags, tmp])
    finally:
        Path(tmp).unlink(missing_ok=True)
    combined = (result.stdout or "") + (result.stderr or "")
    # bd errors "nothing to commit" when an import changes nothing — that IS the idempotent no-op
    # a re-run should produce (the upsert created zero duplicates), so treat it as success.
    if result.returncode != 0 and "nothing to commit" in combined:
        typer.echo("nothing to import — already up to date")
        return 0, ""
    if combined.strip():
        typer.echo(combined.rstrip())
    return _rc_error(result)


def export_jsonl(cwd, *, all_=True, output=None):
    """The ONE bulk read of a hive's issue rows: ``bd export [--all]`` as JSONL text.

    Never a per-bead loop (``bd history`` costs ~20 s per bead; backfill-platform-adr.md section
    5). With ``output`` the rows go to that file and the text is ``""``. Returns ``None`` when bd
    fails, like :func:`json`; callers that must not proceed on a failed read raise themselves."""
    res = routes(cwd).issue_export_jsonl(all_=all_, output=output)
    if res.returncode != 0:
        _warn_missing_binary(res, cwd)
        return None
    return res.stdout or ""


def _import(import_args, cwd):
    """CLI wrapper over `import_labeled`: echo the error to stderr, return the exit code."""
    code, error = import_labeled(import_args, cwd)
    if error:
        typer.echo(f"✗ {error}", err=True)
    return code


_WISP_MOLECULE_QUERY = ["mol", "wisp", "list", "--all", "--json"]


def _without_bd_global_flags(args) -> list[str]:
    """Return bd's command tokens with Cobra persistent flags and their values removed.

    Cobra persistent flags are valid before, between, or after subcommands. Classification
    cannot simply discard tokens beginning with ``-``: a value such as ``ops/a`` would remain and
    shift the command path in ``mol --actor ops/a squash``. The flag set and the pflag spellings
    are owned by :func:`beadhive.guard.strip_bd_global_flags` (one list, aligned with the pinned
    ``bd --help``); unknown flags stay in the token stream."""
    return guard.strip_bd_global_flags(args)


def _is_guarded_wisp_cleanup(args) -> bool:
    """Whether ``args`` names one of bd's two destructive wisp cleanup shapes.

    Start at bd's actual verb so leading global flags (for example ``-C <dir>``) cannot hide
    the command from the guard. Flags within the command do not affect the classification:
    every ``mol squash`` is destructive, while GC is guarded specifically for the ``--closed``
    mode that can reclaim completed steps from a still-open molecule.
    """
    command = _without_bd_global_flags(args)
    # An empty token is skipped as cobra skips it finding the subcommand (`mol '' squash`).
    positionals = [token for token in command if token and not token.startswith("-")]
    if guard.bd_verb(args) == guard.UNPARSED_VERB and "mol" in positionals:
        # An unknown flag before the verb may have taken a value that now leads the stream:
        # fail closed by classifying from the first `mol` (bh-phghi).
        positionals = positionals[positionals.index("mol") :]
    closed = any(
        token == "--closed"
        or (
            str(token).startswith("--closed=")
            and str(token).partition("=")[2].strip().lower() in ("1", "true", "yes", "on")
        )
        for token in args
    )
    return positionals[:2] == ["mol", "squash"] or (
        positionals[:3] == ["mol", "wisp", "gc"] and closed
    )


def _open_wisp_molecules(payload) -> list[tuple[str, str]]:
    """Extract ``(id, title)`` for every non-closed wisp root in bd's JSON response.

    Real stores contain both ``molecule`` roots (formula-instantiated wisps) and ``epic`` roots
    (ephemeral root issues). Querying with ``--type molecule`` therefore proves too little. The
    unfiltered response includes child tasks and gates too; only the two root types participate in
    the hive-wide safety decision.
    """
    rows = payload.get("wisps", []) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("the `wisps` field is not a list")
    found: list[tuple[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("a wisp entry is not an object")
        root_type = (
            str(
                row.get("type", row.get("Type", row.get("issue_type", row.get("IssueType", ""))))
                or ""
            )
            .strip()
            .lower()
        )
        if not root_type:
            raise ValueError("a wisp entry is missing type")
        if root_type not in ("epic", "molecule"):
            continue
        status = str(row.get("status", row.get("Status", "")) or "").strip().lower()
        if status == "closed":
            continue
        wisp_id = str(row.get("id", row.get("ID", "")) or "").strip()
        title = str(row.get("title", row.get("Title", "")) or "").strip()
        if not wisp_id or not status:
            raise ValueError("a wisp entry is missing id or status")
        found.append((wisp_id, title))
    return found


def wisp_cleanup_refusal(args, cwd) -> str:
    """Refuse destructive wisp cleanup while any wisp molecule is open in this hive.

    ``bd mol wisp gc --closed`` operates hive-wide and can erase the already-completed steps of
    an in-flight molecule. ``bd mol squash`` can instead delete its open steps and auto-close the
    root. The only safe precondition bh can establish is therefore hive-wide too. Query/parse
    failures fail closed: inability to prove there are no open molecules is not evidence that
    destructive cleanup is safe.

    ``BH_DEBUG=1`` is the standing explicit operator escape hatch, matching the other bh
    convention guards. This only protects commands routed through ``bh bd``; raw ``bd`` is
    necessarily outside bh's control.
    """
    if not _is_guarded_wisp_cleanup(args) or config._env_flag("debug"):
        return ""
    res = run(
        _WISP_MOLECULE_QUERY,
        cwd,
        capture=True,
        hive_aware=False,
        pin_process_cwd=True,
        forward=True,
    )
    if res.returncode != 0:
        return (
            "✗ refusing destructive wisp cleanup: could not verify hive-wide wisp molecule "
            f"state ({err_detail(res)}).\n"
            "  Verify safety independently, then set BH_DEBUG=1 to override."
        )
    try:
        payload = _json.loads(res.stdout or "")
        open_molecules = _open_wisp_molecules(payload)
    except (ValueError, TypeError) as exc:
        return (
            "✗ refusing destructive wisp cleanup: could not parse hive-wide wisp molecule "
            f"state ({exc}).\n"
            "  Verify safety independently, then set BH_DEBUG=1 to override."
        )
    if not open_molecules:
        return ""
    names = ", ".join(f"{wid} ({title})" if title else wid for wid, title in open_molecules)
    return (
        "✗ refusing destructive wisp cleanup while open wisp molecule(s) exist hive-wide: "
        f"{names}.\n"
        "  Finish or close every wisp molecule first. If an operator has independently verified "
        "cleanup is safe, set BH_DEBUG=1 to override."
    )


def _run_one(args, cwd, cfg=None):
    # The host-lease gate, PER TARGET (bh-edvs): `bh work claim` refuses when this host is not
    # the hive's leased primary, and `bh bd update --claim` — the same write — must too. Here
    # rather than in `passthrough` below because `-a`/`-r` fan out across hives holding
    # different leases; returning 1 lets `route.fan_out` fail this hive and still run the rest.
    refusal = guard.bd_write_refusal(args, cwd, cfg=cfg)
    if refusal:
        typer.echo(refusal, err=True)
        return 1
    refusal = wisp_cleanup_refusal(args, cwd)
    if refusal:
        typer.echo(refusal, err=True)
        return 1
    if args and args[0] == "create":
        return _create(args[1:], cwd)
    if args and args[0] == "import":
        return _import(args[1:], cwd)
    from . import engine

    extra = {}
    if engine.is_long_transfer(args):  # short verbs keep run()'s default timeout untouched
        info = engine.transfer_timeout(args, cwd)
        extra = {
            "timeout": info.seconds,
            "timeout_info": info,
            "env": engine.transfer_env(args, cwd, info=info),
        }
    with contextlib.ExitStack() as held:
        if guard.is_store_publish(args):
            # A passthrough that can push the store (`bh bd dolt push`, `bh bd sync`,
            # `bh bd federation sync`, `bh bd sql` running DOLT_PUSH) takes the same per-store
            # push lock Engine.push_state holds (bh-x1g80e.3), so an operator push never
            # overlaps a managed one of the same store on this host. `state_push` is resolved
            # at the call: it imports this module.
            state_push = importlib.import_module("beadhive.state_push")
            try:
                held.enter_context(state_push.store_lock(cwd))
                held.enter_context(state_push.unrecorded_push(state_push.store_key(cwd)))
            except OSError as exc:
                typer.echo(
                    f"✗ cannot take this store's push lock, so the push did not run: {exc}",
                    err=True,
                )
                return 1
        res = run(args, cwd, hive_aware=False, pin_process_cwd=True, forward=True, **extra)
    return res.returncode


def passthrough(mode, target, args):
    route.reject_inline_flags(args)
    guard.guard_bd(args, resolve_actor())  # no GitHub push (bh contrib publish only)
    cfg = config.load() if mode != "cwd" else {}
    tgts = route.targets(cfg, mode, target)
    try:
        route.fan_out(tgts, lambda _label, cwd: _run_one(args, cwd, cfg))
    finally:
        route.invalidate_targets(cfg, tgts)  # a passthrough may have mutated the hive
