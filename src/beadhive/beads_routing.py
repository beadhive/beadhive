"""The one composition decision for the beadhive-core command cohorts (bh-sy36q.6).

Every migrated work/planning cohort — lifecycle (``assign`` / ``claim`` / ``resume`` / ``abandon``
and submit's bead-state half, :mod:`beadhive.work_lifecycle`), molecule filing
(:mod:`beadhive.plan_filing`), ready/schedule/claim-next (:mod:`beadhive.work_queue`), and molecule
progress / swarm / dispatch polling / local-loop state (:mod:`beadhive.dispatch_state`) — opens its
Beads session HERE, and nowhere else. Two things are decided in this one place:

* **Default: beadhive-core.** Each seam asks :func:`hive_session` for an unopened session against
  the hive's one supervised Beads service (``bh host beads``) and, when it opens, serves the
  command through the ``beadhive_core`` handler. Nothing here ever starts ``bd serve``.
* **Pre-execution CLI-compatibility selection — only when the route allows it.** When no capable
  session can be opened — no service running, an embedded-Dolt hive Beads 1.3 cannot serve, a
  missing capability, a synthetic ``entry`` that cannot address a hive — :func:`hive_session`
  raises :class:`beadhive_core.SessionUnavailable` (or the client's ``ServiceError`` /
  ``IncompatibleService``, see :func:`unavailable_errors`) BEFORE the first Beads operation. The
  seam then asks :func:`allow_cli_route` whether it may select its named ``bd`` route for the
  whole command. It is never a retry: once the API route is selected, a failing call is reported,
  not replayed.

**The route: ``work.beads.route`` (bh-m36pc).** A per-hive config key (per-hive > global >
default) with three values, resolved by :func:`route`:

* ``api`` (the default): the supervised service only. :func:`allow_cli_route` refuses, so every
  migrated cohort fails closed with one ``✗`` line naming ``bh host beads start --hive <hive>``
  and this key (:class:`BeadsServiceRequired`, exit 1). No ``bd`` route is selected silently.
* ``api+cli-fallback``: the bh-sy36q.6 behavior, kept as a named opt-in — the API when a capable
  session opens, else the seam's ``bd`` route, selected before execution.
* ``cli``: the ``bd`` route always — :func:`hive_session` refuses before resolving anything.

An unknown value is refused loudly (:class:`BeadsRouteConfigInvalid`, exit 2), never defaulted.

``approve`` / ``bounce`` (:mod:`beadhive.work_review`, bh-bwnys.1) join the cohort
(bh-vx6qni.6): :func:`route` selects their session there too (``CliReviewSession`` is their ``bd``
route), so the default ``api`` still fails closed with no service and a hive that opts in runs
them through ``bd``.

**Route-aware shell reads (bh-6jtufc).** A seam that holds an open API session also binds it to
:mod:`beadhive.bd`'s read port (:func:`bind_reads`), so ``bd.show`` / ``child_rows`` /
``children`` / ``config_list`` / ``config_get`` calls for the same hive made while the session is
open are answered over it (:class:`SessionBeadReads`) instead of spawning ``bd``. Nothing opens a
session for this: a read is moved only where the 0.31 s open is already paid. No session bound —
the ``cli`` route, a fallback-selected command, another hive, a worktree path, a FORWARDED
checkout — and every read is the ``bd`` subprocess it always was.

**Route-aware shell writes (bh-tue9d1).** :func:`bind_session` binds the same session for the
api-ready writes too: ``bd.routes(main)``'s label add/remove, comment add, dependency add/remove
and one-key metadata document answer over it through the operation matrix
(:class:`SessionBeadWrites`) instead of spawning ``bd``. A write the session declines before
sending (capability not advertised, no actor) runs on the CLI; a write that was sent and failed or
came back unknown is reported and never replayed through ``bd``. Gates, set-state, merge-slot,
config set, history, dolt, sql and init stay CLI by design.

Read-after-write: on a checkout that does not forward, the command's ``bd`` subprocess writes and
its session reads reach the same Dolt server, and each session read is a fresh request after the
write's process has exited (committed), so a read sees the command's earlier writes. On a
forwarded checkout ``bd`` (reads and writes) goes to the primary while the session would read
this frame's own service, so no session is bound there (:func:`bind_reads`).

``beadhive_core`` is resolved lazily by name — ``src/beadhive`` never imports a workspace package
statically (``scripts/check_package_imports.py``).
"""

from __future__ import annotations

import contextlib
import importlib
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import typer

from . import bd, host_beads, log, registry
from .config_consumer_ports import work_settings as config

ROUTE_API = "api"
ROUTE_CLI = "cli"

#: The per-hive route key (bh-m36pc) and its values; see the module docstring.
CONFIG_KEY = "work.beads.route"
ROUTE_API_CLI_FALLBACK = "api+cli-fallback"
CONFIG_ROUTES = (ROUTE_API, ROUTE_API_CLI_FALLBACK, ROUTE_CLI)


class BeadsRouteConfigInvalid(typer.Exit):
    """``work.beads.route`` names none of ``api`` / ``api+cli-fallback`` / ``cli``: exit 2.

    Rendered once by :func:`configured_route` and never one of the errors a seam maps onto its
    CLI-compatibility route — a mistyped key fails the command.
    """

    def __init__(self, value: Any) -> None:
        super().__init__(code=2)
        choices = ", ".join(repr(choice) for choice in CONFIG_ROUTES)
        self.message = f"{CONFIG_KEY}={value!r} is not a Beads route; use one of {choices}"

    def __str__(self) -> str:
        return self.message


class BeadsServiceRequired(typer.Exit):
    """No capable Beads session, and the route (``api``) forbids the ``bd`` route: exit 1.

    Raised by :func:`allow_cli_route` after it renders the one ``✗`` diagnostic, which names the
    command that starts the hive's service and the key that opts the hive into the ``bd`` route.
    """

    def __init__(self, hive: str, detail: str) -> None:
        super().__init__(code=1)
        self.hive = hive
        self.message = (
            f"no capable Beads session for {hive}: {detail}. {CONFIG_KEY} is {ROUTE_API!r}, so "
            f"the bd CLI route is not selected — start the service with "
            f"`{host_beads.start_command(hive)}`, or set {CONFIG_KEY} to "
            f"{ROUTE_API_CLI_FALLBACK!r} (or {ROUTE_CLI!r}) for this hive"
        )

    def __str__(self) -> str:
        return self.message


def _core() -> Any:
    return importlib.import_module("beadhive_core")


def configured_route(entry: Any, cfg: dict | None = None) -> str:
    """The hive's ``work.beads.route`` (per-hive > global > ``api``), refused loudly if unknown."""
    hive = entry if isinstance(entry, dict) else None
    value = config.beads_route(cfg, hive)
    if value not in CONFIG_ROUTES:
        refusal = BeadsRouteConfigInvalid(value)
        typer.echo(f"✗ {refusal}", err=True)
        raise refusal
    return str(value)


def route(entry: Any, cfg: dict | None = None) -> str:
    """The effective route for ``entry``'s hive: ``api`` | ``api+cli-fallback`` | ``cli``."""
    return configured_route(entry, cfg)


def _hive_label(entry: Any) -> str:
    try:
        return registry.hive_key(entry)
    except (KeyError, TypeError):
        return "<hive>"


def allow_cli_route(entry: Any, exc: BaseException) -> None:
    """Gate a seam's ``bd`` route on ``exc`` (a no-capable-session error): return to select it.

    Under ``api`` this renders one ``✗`` line and raises :class:`BeadsServiceRequired` from
    ``exc`` instead, so the command fails closed; under ``api+cli-fallback`` / ``cli`` it returns
    and the seam selects its ``bd`` route exactly as before bh-m36pc.
    """
    if route(entry) != ROUTE_API:
        return
    refusal = BeadsServiceRequired(_hive_label(entry), str(exc) or type(exc).__name__)
    typer.echo(f"✗ {refusal}", err=True)
    raise refusal from exc


def hive_session(main: Path, entry: Any, capabilities: frozenset[str]) -> Any:
    """An unopened session against the hive's one supervised Beads service, never started here.

    Raises :class:`beadhive_core.SessionUnavailable` — which every migrated seam turns into its
    CLI-compatibility route when :func:`allow_cli_route` permits — when the ``cli`` route is
    selected (by ``work.beads.route``), when the hive cannot be served at all, or when ``entry``
    cannot address a hive (several read-only surfaces pass a synthetic ``{"prefix": ...}`` entry
    deliberately; see ``tests/test_mcp_strict_bd_reads.py``). An absent or stale service surfaces
    as the client's ``ServiceError`` when the session is resolved or opened, which
    :func:`unavailable_errors` also names.
    """
    core = _core()
    if route(entry) == ROUTE_CLI:
        raise core.SessionUnavailable(
            f"{CONFIG_KEY}={ROUTE_CLI}: the hive selects the CLI-compatibility route"
        )
    try:
        return host_beads.resolve_session(main, capabilities, entry=entry)
    except host_beads.HiveNotServable as exc:
        raise core.SessionUnavailable(str(exc)) from exc
    except (KeyError, TypeError) as exc:
        raise core.SessionUnavailable(f"cannot address hive from entry {entry!r}: {exc}") from exc


def unavailable_errors() -> tuple[type[BaseException], ...]:
    """Every error meaning "no capable session — select the CLI-compatibility route".

    ``IncompatibleService`` (whose subclass ``CapabilityMissing`` is the missing-capability case),
    the supervised-service ``ServiceError`` family, and ``SessionUnavailable`` — imported lazily
    so this module never statically imports a workspace package.
    """
    client = importlib.import_module("beadhive_beads_client")
    service = importlib.import_module("beadhive_beads_client.service")
    return (client.IncompatibleService, service.ServiceError, _core().SessionUnavailable)


# ---- route-aware shell reads (bh-6jtufc) -----------------------------------------------------

_UTC = re.compile(r"\+00:00$")

#: ``bd list`` flags the session's ``issues.list`` spells (as ``all_`` / ``include_infra``). A
#: ``child_rows`` read carrying any other flag is not served: ``bd`` answers it.
_LIST_FLAGS = frozenset({"--all", "--include-infra"})


def spelled_as_bd(value: Any) -> Any:
    """``value`` with its ``..._at`` timestamps spelled as ``bd`` prints them (``Z``, not
    ``+00:00``), so a row from either route renders identically. A ``metadata`` document is
    DATA, never touched: it is stored and compared whole, and a string inside it that looks like
    a timestamp is the document's own.

    Measured on bd 1.3.4 (bh-6jtufc): with this respelling, ``get_issue`` (no comments, no
    dependents) equals ``bd show --json`` and ``list_issues(parent=…, sort="priority")`` equals
    ``bd list --parent … --limit 0`` field for field."""
    if isinstance(value, dict):
        return {
            key: (
                item
                if key == "metadata"
                else _UTC.sub("Z", item)
                if key.endswith("_at") and isinstance(item, str)
                else spelled_as_bd(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [spelled_as_bd(item) for item in value]
    return value


def _read_failures() -> tuple[type[BaseException], ...]:
    """A failed read over an open session: the client's typed errors (all ``RuntimeError``),
    transport errors, and a malformed answer (a missing or mistyped field of a typed model)."""
    httpx = importlib.import_module("httpx")
    return (
        RuntimeError,
        OSError,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        httpx.HTTPError,
    )


class SessionBeadReads:
    """:class:`beadhive.bd.SessionReads` over one OPEN, context-verified ``BeadsSession``.

    Each read answers exactly as its ``bd`` route does — ``bd show``'s object, ``bd list
    --parent``'s rows, ``bd config``'s map — or raises :class:`beadhive.bd.NotServed` before
    sending anything when it cannot: the session lacks the capability, a ``bd list`` flag has no
    API spelling, or a setting asked for is redacted by name (the service withholds e.g.
    ``bh.pairing.secret_scan.*``; reading that as "unset" would change the policy).

    A read that FAILS once sent is not replayed through ``bd`` (the route rule every cohort
    follows); it returns the ``None`` the ``bd`` route returns for a failed read, and logs.
    """

    def __init__(self, session: Any) -> None:
        self._session = session

    def _require(self, capability: str) -> None:
        context = getattr(self._session, "context", None)
        capabilities = getattr(context, "capabilities", None)
        if not isinstance(capabilities, (list, tuple, set, frozenset)):
            raise bd.NotServed(capability)
        if capability not in capabilities:
            raise bd.NotServed(capability)

    def _call(self, operation: str, *args: Any, **kwargs: Any) -> Any:
        return _core().default_table().call_api(self._session, operation, *args, **kwargs)

    @staticmethod
    def _failed(operation: str, exc: BaseException) -> None:
        log.get_logger("beadhive.bd").warning(
            "session_read_failed", operation=operation, error=str(exc) or type(exc).__name__
        )

    def show(self, bead: str) -> dict | None:
        self._require("issues.get")
        client = importlib.import_module("beadhive_beads_client")
        try:
            return spelled_as_bd(self._call("work.issue.get", bead).to_dict())
        except client.ServiceProblem as exc:
            if getattr(exc.problem, "code", "") != "not_found":
                self._failed("work.issue.get", exc)
            return None
        except _read_failures() as exc:
            self._failed("work.issue.get", exc)
            return None

    def states_for(self, ids: Sequence[str], dim: str) -> dict[str, str]:
        """State ``dim`` for every requested id from ``batchGet`` calls (``issues.batchGet``, bd
        1.4): one request per :data:`BATCH_GET_MAX_IDS` ids instead of one per bead.

        Same answer as :func:`beadhive.bd.states_for`'s ``bd list --id`` read: first-request
        order, duplicates collapsed, and a missing id, a read that failed once sent, or an unset
        dimension is ``""``. Only labels are read, which is exactly the hydration ``batchGet``
        returns. A server without the capability raises :class:`beadhive.bd.NotServed` before
        anything is sent, and ``bd`` answers."""
        self._require("issues.batchGet")
        client = importlib.import_module("beadhive_beads_client")
        requested = list(dict.fromkeys(str(bead_id) for bead_id in ids))
        values = {bead_id: "" for bead_id in requested}
        query_ids = [bead_id for bead_id in requested if bead_id]
        prefix = f"{dim}:"
        cap = client.BATCH_GET_MAX_IDS
        try:
            for start in range(0, len(query_ids), cap):
                result = self._call("work.issue.batch-get", query_ids[start : start + cap])
                for issue in result.issues:
                    bead_id = str(issue.id)
                    if bead_id not in values:
                        continue
                    labels = issue.labels if isinstance(issue.labels, list) else []
                    for label in labels:
                        if str(label).startswith(prefix):
                            values[bead_id] = str(label)[len(prefix) :]
                            break
        except _read_failures() as exc:
            self._failed("work.issue.batch-get", exc)
            return {bead_id: "" for bead_id in requested}
        return values

    def child_rows(
        self, parent: str, extra: Sequence[str], *, include_closed: bool
    ) -> list[dict] | None:
        flags = set(extra)
        if include_closed:
            flags.add("--all")
        if not flags <= _LIST_FLAGS:
            raise bd.NotServed(f"bd list flags {sorted(flags - _LIST_FLAGS)}")
        self._require("issues.list")
        rows: list[dict] = []
        cursor: str | None = None
        try:
            while True:
                page = self._call(
                    "work.issue.list",
                    parent=parent,
                    sort="priority",  # ``bd list``'s order; the API's default is by creation
                    limit=0,  # ``--limit 0``: no window
                    cursor=cursor,
                    all_="--all" in flags,
                    include_infra="--include-infra" in flags,
                )
                rows.extend(spelled_as_bd(item.to_dict()) for item in page.items)
                cursor = page.next_cursor if page.has_more else None
                if not isinstance(cursor, str) or not cursor:
                    return rows
        except _read_failures() as exc:
            self._failed("work.issue.list", exc)
            return None

    @staticmethod
    def _value(setting: Any) -> str:
        value = getattr(setting, "value", None)
        return value if isinstance(value, str) else ""

    def _config_list(self, prefix: str) -> dict:
        page = self._call("work.config.list")
        if page.has_more:  # one page is the whole store today; a partial map would read as unset
            raise bd.NotServed("the settings list has more than one page")
        wanted = [item for item in page.items if str(item.key).startswith(prefix)]
        if any(item.redacted for item in wanted):
            raise bd.NotServed("a requested setting is redacted by the service")
        return {str(item.key): self._value(item) for item in wanted}

    def config_list(self, prefix: str) -> dict | None:
        if not prefix:  # the whole map: ``bd config list``'s envelope is not the service's to fake
            raise bd.NotServed("config list without a key prefix")
        self._require("config.list")
        try:
            return self._config_list(prefix)
        except _read_failures() as exc:
            self._failed("work.config.list", exc)
            return None

    def config_get(self, key: str) -> dict | None:
        self._require("config.get")
        try:
            setting = self._call("work.config.get", key)
            if setting.redacted:
                raise bd.NotServed("the setting is redacted by the service")
            # ``bd config get --json`` also prints its envelope's ``schema_version``; that is
            # bd's output version, not the setting's, and no reader consumes it
            return {"key": key, "value": self._value(setting)}
        except _read_failures() as exc:
            self._failed("work.config.get", exc)
            return None


# ---- session-served shell writes (bh-tue9d1) ----------------------------------------
#
# Session-served shell writes (bh-tue9d1): the api-ready write routes the shell still spawned
# ``bd`` for, answered over the Beads session a seam already holds.
#
# :mod:`beadhive.bd` carries the port (:class:`beadhive.bd.SessionWrites`) and the session-first
# wrapper over ``CliRoutes``; a seam that holds an open session binds this module's
# :class:`SessionBeadWrites` beside its reads (:func:`beadhive.beads_routing.bind_session`). Nothing
# here opens a session or starts a service.
#
# Every call goes through the operation matrix — ``default_table().select_api`` decides whether
# the row is servable on this session BEFORE anything is sent, and ``call_api`` makes the one call;
# the session method is never chosen here:
#
# ======================  =================================================
# bh operation            session method (matrix row)
# ======================  =================================================
# label add / remove      ``update_issue`` (``plan.labels.update``)
# comment add             ``add_comment`` (``work.feedback.comment.add``)
# dependency add          ``add_dependencies`` (``work.dependencies.add``)
# dependency remove       ``remove_dependency`` (``work.dependencies.remove``)
# one-key metadata doc    ``get_issue`` (``work.issue.get``) then
#                         ``compare_and_set_metadata``
#                         (``plan.metadata.compare-and-set``)
# ======================  =================================================
#
# **Declined before sending** (:class:`beadhive.bd.NotServed`, the CLI route runs): the matrix
# cannot serve the row on this session (capability not advertised, a gated row without its
# capability), or the write has no actor to attribute it to — ``bd`` would fall back to its own
# ambient identity, which the API has no equivalent of.
#
# **After sending, never the CLI**: a refusal (:class:`ServiceProblem`) is a nonzero
# :class:`~beadhive.bd.WriteResult` carrying the service's own words; a lost response
# (:class:`IndeterminateWrite`) or any other failure past the send is a nonzero result saying the
# write may have committed and must be read before retrying. Replaying an HTTP write through ``bd``
# could apply it twice.


def _client() -> Any:
    return importlib.import_module("beadhive_beads_client")


def _models() -> Any:
    return importlib.import_module("bd_api_v0_client.models")


def _failed(message: str) -> bd.WriteResult:
    return bd.WriteResult(returncode=1, stderr=f"Error: {message}\n")


class SessionBeadWrites:
    """:class:`beadhive.bd.SessionWrites` over one OPEN, context-verified ``BeadsSession``."""

    def __init__(self, session: Any) -> None:
        self._session = session

    # -- the matrix ------------------------------------------------------------------------

    def _decline_unless_servable(self, *operations: str) -> None:
        """Select every named matrix row against the session's capabilities; a row the session
        cannot serve declines the whole write before anything is sent."""
        client = _client()
        context = getattr(self._session, "context", None)
        capabilities = getattr(context, "capabilities", None)
        if not isinstance(capabilities, (list, tuple, set, frozenset)):
            raise bd.NotServed("no session context")
        table = _core().default_table()
        for operation in operations:
            try:
                table.select_api(operation, capabilities)
            except (client.CapabilityMissing, client.CliCompatibilityRequired) as exc:
                raise bd.NotServed(str(exc)) from exc

    @staticmethod
    def _need_actor(actor: str) -> None:
        if not actor:
            raise bd.NotServed("no actor to attribute the write to")

    def _call(self, operation: str, *args: Any, **kwargs: Any) -> Any:
        return _core().default_table().call_api(self._session, operation, *args, **kwargs)

    def _send(self, operation: str, bead: str, send: Any) -> bd.WriteResult:
        """Run one matrix call and shape its outcome like a ``bd`` process: done, refused, or
        outcome unknown — and in none of the three a retry through ``bd``."""
        client = _client()
        try:
            send()
        except client.ServiceProblem as exc:
            problem = exc.problem
            detail = getattr(problem, "detail", "") or ""
            code = getattr(problem, "code", "") or ""
            return _failed(f"{operation} refused by Beads for {bead}: {code} {detail}".rstrip())
        except client.IndeterminateWrite:
            log.get_logger("beadhive.bd").warning(
                "session_write_indeterminate", operation=operation, bead=bead
            )
            return _failed(
                f"{operation} for {bead}: outcome unknown — the write may have committed; read "
                "the bead before retrying (never replayed through bd)"
            )
        except _read_failures() as exc:
            log.get_logger("beadhive.bd").warning(
                "session_write_failed", operation=operation, bead=bead, error=str(exc)
            )
            return _failed(
                f"{operation} for {bead} failed after it was sent ({exc or type(exc).__name__}); "
                "the write may have committed — read the bead before retrying"
            )
        return bd.WriteResult()

    # -- labels ----------------------------------------------------------------------------

    def _patch_labels(self, bead: str, actor: str, **patch: list[str]) -> bd.WriteResult:
        self._need_actor(actor)
        self._decline_unless_servable("plan.labels.update")
        models = _models()
        request = models.UpdateIssueRequest(actor=actor, patch=models.IssuePatchBody(**patch))
        return self._send(
            "label update",
            bead,
            lambda: self._call("plan.labels.update", bead, request),
        )

    def add_label(self, bead: str, label: str, *, actor: str) -> bd.WriteResult:
        return self._patch_labels(bead, actor, add_labels=[label])

    def remove_label(self, bead: str, label: str, *, actor: str) -> bd.WriteResult:
        return self._patch_labels(bead, actor, remove_labels=[label])

    # -- comments --------------------------------------------------------------------------

    def comment_add(self, bead: str, body: str, *, author: str, actor: str) -> bd.WriteResult:
        self._need_actor(actor)
        if not author:
            raise bd.NotServed("no author for the comment")
        self._decline_unless_servable("work.feedback.comment.add")
        request = _models().AddCommentRequest(author=author, text=body)
        return self._send(
            "comment add",
            bead,
            lambda: self._call("work.feedback.comment.add", bead, request),
        )

    # -- dependencies ----------------------------------------------------------------------

    def dependency_add(self, source: str, target: str, type_: str, *, actor: str) -> bd.WriteResult:
        self._need_actor(actor)
        self._decline_unless_servable("work.dependencies.add")
        models = _models()
        edge = models.DependencyEdge(issue_id=source, depends_on_id=target, type_=type_)
        request = models.AddDependenciesRequest(actor=actor, edges=[edge])
        return self._send(
            "dependency add",
            source,
            lambda: self._call("work.dependencies.add", request),
        )

    def dependency_remove(self, source: str, target: str, *, actor: str) -> bd.WriteResult:
        self._need_actor(actor)
        self._decline_unless_servable("work.dependencies.remove")
        models = _models()
        request = models.RemoveDependencyRequest(actor=actor, issue_id=source, depends_on_id=target)
        return self._send(
            "dependency remove",
            source,
            lambda: self._call("work.dependencies.remove", request),
        )

    # -- one metadata document -------------------------------------------------------------

    def set_metadata_document(
        self, bead: str, key: str, document: Any, *, actor: str
    ) -> bd.WriteResult:
        """Rewrite ONE top-level metadata key whole: read the key, then swap it guarded by the
        value just read (absent is expected absent). A lost race is a refusal that wrote
        nothing; ``bd update --metadata`` would have overwritten it."""
        self._need_actor(actor)
        self._decline_unless_servable("work.issue.get", "plan.metadata.compare-and-set")
        client = _client()
        try:
            details = self._call("work.issue.get", bead)
        except client.ServiceProblem as exc:
            problem = exc.problem
            return _failed(
                f"metadata update refused by Beads for {bead}: "
                f"{getattr(problem, 'code', '')} {getattr(problem, 'detail', '')}".rstrip()
            )
        except (client.SessionTimeout, *_read_failures()) as exc:
            return _failed(f"metadata update for {bead}: the read before the swap failed: {exc}")
        metadata = details.to_dict().get("metadata")
        present = isinstance(metadata, dict) and key in metadata
        fields: dict[str, Any] = {"actor": actor, "key": key, "value": document}
        if present:
            fields["expected"] = metadata[key]
        request = _models().CompareAndSetMetadataRequest(**fields)
        outcome: list[Any] = []

        def swap() -> None:
            outcome.append(self._call("plan.metadata.compare-and-set", bead, request))

        result = self._send("metadata update", bead, swap)
        if result.returncode == 0 and not getattr(outcome[0], "swapped", False):
            return _failed(
                f"{key} of {bead} changed since it was read — nothing was written; "
                "re-read and retry"
            )
        return result


@contextlib.contextmanager
def bind_session(main: Path, session: Any) -> Iterator[None]:
    """:func:`bind_reads` AND the session-served api-ready writes (bh-tue9d1) for ``main``'s hive:
    :mod:`beadhive.bd`'s label / comment / dependency / one-key-metadata routes answer over
    ``session`` through the operation matrix (:class:`SessionBeadWrites`) until the block exits.
    The same forwarded-checkout rule applies: nothing is bound there."""
    if _forwarded(main):
        log.get_logger("beadhive.bd").debug("session_reads_not_bound", reason="forwarded")
        yield
        return
    writes = SessionBeadWrites(session)
    with bd.serving_reads(main, SessionBeadReads(session)), bd.serving_writes(main, writes):
        yield


def _forwarded(main: Path) -> bool:
    """Whether ``main``'s checkout carries a forward marker (``bh hive forward point``).

    Deliberately wider than the engine's own forward decision (which also drops the marker under
    an ``open`` / ``fenced`` write policy): declining to bind costs only the ``bd`` subprocess
    reads of before, while binding on a forwarded checkout would read this frame's service while
    ``bd`` writes reach the primary — a stale read after the command's own write."""
    try:
        return importlib.import_module("beadhive.hive_forward").read_marker(main) is not None
    except Exception:  # noqa: BLE001 - an unreadable marker: assume forwarding, keep the bd route
        return True


@contextlib.contextmanager
def bind_reads(main: Path, session: Any) -> Iterator[None]:
    """Serve :mod:`beadhive.bd`'s reads for the hive at ``main`` from ``session`` — already open
    and context-verified by the caller's seam — until the block exits. Enter it AFTER the session
    (an ``ExitStack`` unwinds it first).

    A forwarded checkout (:func:`_forwarded`) binds nothing: its ``bd`` reads and writes go to the
    primary's server, so every read keeps that ``bd`` route."""
    if _forwarded(main):
        log.get_logger("beadhive.bd").debug("session_reads_not_bound", reason="forwarded")
        yield
        return
    with bd.serving_reads(main, SessionBeadReads(session)):
        yield
