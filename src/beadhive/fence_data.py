"""The product in-data fence adapter: install, guard check, identity, and the M1 data switch.

bh-uz46l (P-M1), ADR ``docs/design/hive-writer-partitioning-adr.md`` §2 and conditions 1–3, 9
and 12. One :class:`FenceNode` is one node's copy of a hive's Dolt data, reached through one of
two engines, exactly as the bead names them:

* **embedded mode** — :class:`DoltCliEngine`: the Dolt CLI on ``.beads/embeddeddolt/<db>`` (bd 1.3
  has no ``bd sql`` in embedded mode). A statement batch is one ``delimiter //`` script; a commit
  is ``dolt add -A`` + ``dolt commit``.
* **server mode** — :class:`BdServerEngine`: a statement batch is one ``bd sql`` call with the
  statements joined by ``;`` (``bh-94yupe``), then ``bd dolt commit`` so the guard's marks
  travel with the write (``bh-vje85`` E7).

What a node does:

* :meth:`FenceNode.install` — the fence + guard in the composed order, idempotent
  (:mod:`beadhive.fence_schema`), then checks that every ``bh_*`` trigger the store's schema
  calls for is present (:meth:`FenceNode.guard_report`): 44 on a schema v66 store, 56 on a v74
  one, read from the store's own tables (:data:`~beadhive.fence_schema.PRESENT_TABLES_QUERY`).
  :meth:`FenceNode.require_writer_ready` is the refusal a node short of them gets when asked to
  act as writer (condition 9; step 2 of adopt asks through :meth:`FenceNode.guard_conformance`).
  A v66 node that bd 1.4 migrates to v74 is short until the install is re-run on it
  (``bh hive fence repair``, :func:`beadhive.fence_cutover.repair`).
* :meth:`FenceNode.provision_ident` — this node's ``bh_local_ident``. Refuses until the
  ``dolt_ignore`` row ``bh_local_%`` is COMMITTED on ``HEAD``, and refuses if the table then
  shows up in ``dolt_status``: the identity is never staged, committed or pushed.
* :class:`~beadhive_hq_storage.HiveFence` (the HQ storage port, bh-jhgum) and
  :class:`~beadhive.failover_reclaim.ReclaimData` (M3's port) for the coexistence adopt, and
  :class:`~beadhive.fence_audit.AuditReader` for :func:`~beadhive.fence_audit.fence_audit`.
  A node is the root composition of the port's Dolt adapter over its own engine
  (:attr:`FenceNode.fence`, :func:`beadhive.hq_storage_composition.dolt_hive_fence`): the bump,
  push, sentinel lookup, sync and guard conformance are the adapter's, and no SQL crosses the
  port. The legacy node operations the cutover and orphan paths still use (:meth:`FenceNode.
  push_main`, :meth:`FenceNode.history_max_epoch`) stay here until ``bh-3kl1k`` moves them
  onto the Dolt-only capabilities.

**The data switch** — :func:`resolve_cut_over` registers itself as
:mod:`beadhive.fence_data_port`'s default resolver when this module is imported (:func:`register`;
every bh process entrypoint imports it before use). The port's own built-in default is "no
adapter", so a process that never imports this module treats every hive as legacy. The resolver
answers a :class:`FenceNode` ONLY for a hive whose local data already carries ``bh_writer``;
every other hive — no local store, an unknown mode, a
store without ``bh_writer``, or a probe that fails before the hive was ever seen cut over —
answers ``None`` and keeps today's legacy behaviour unchanged. Nothing here reads a host or fleet
config key: the hive's own data is the switch (condition 12). The probe is memoised per store
on a cheap filesystem fingerprint of ``.dolt/noms`` (manifest bytes + entry sizes), so an
unchanged store is probed once per process.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import errno
import importlib
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar

from beadhive_hq_storage import (
    BumpOutcome,
    BumpRequest,
    EpochFloor,
    LookupOutcome,
    OperationId,
    Outcome,
    StorageUnavailable,
    SyncReport,
    require_capability,
)
from beadhive_hq_storage import GuardReport as PortGuardReport

from . import fence_data_port, fence_schema, log, store_locator, writer_adopt
from .fence_schema import (
    IGNORE_PATTERN,
    INSTALL_COMMIT_MESSAGE,
    LOCAL_IDENT_TABLE,
    quote,
)
from .run import run
from .writer_adopt import DataUnreachable, WriterRow

if TYPE_CHECKING:
    from beadhive_hq_storage_dolt import DoltHiveFence

__all__ = [
    "DEFAULT_TIMEOUT",
    "HELD_SESSION_ENV",
    "BdServerEngine",
    "DoltCliEngine",
    "FenceEngine",
    "FenceError",
    "FenceNode",
    "GuardIncomplete",
    "GuardReport",
    "HeldFailed",
    "HeldSession",
    "IdentNotIgnored",
    "IdentStaged",
    "InstallReport",
    "ServerEndpoint",
    "SqlFailed",
    "engine_for",
    "ensure_replica_ident",
    "held_query",
    "held_session_enabled",
    "held_session_for",
    "node_for",
    "read_only",
    "register",
    "reset_held_sessions",
    "reset_probe_cache",
    "resolve_cut_over",
    "server_endpoint",
]

C = TypeVar("C")

DEFAULT_TIMEOUT = 120.0
_REMOTE = "origin"
_BRANCH = "main"
#: Push output that means "lost the race" (a non-fast-forward), not "could not reach the remote".
_NON_FF_MARKERS = (
    "non-fast-forward",
    "rejected",
    "fetch first",
    "behind its remote",
    "behind the remote",
)


# =============================================================================================
# Errors
# =============================================================================================


class FenceError(RuntimeError):
    """The in-data fence could not be installed, read or provisioned."""


class SqlFailed(FenceError, StorageUnavailable):
    """A statement failed on the node's engine. Also the port's
    :class:`~beadhive_hq_storage.StorageUnavailable`, so a node's own reads honour the
    :class:`~beadhive_hq_storage.HiveFence` contract."""


class GuardIncomplete(FenceError):
    """This node lacks a ``bh_*`` trigger its schema calls for (or the guard procedure): it
    refuses to act as writer (condition 9, ``bh-jbb6r`` E6)."""


class IdentNotIgnored(FenceError):
    """``bh_local_ident`` provisioning refused: the ``dolt_ignore`` row ``bh_local_%`` is not
    committed on ``HEAD``, so the identity table could be staged and pushed."""


class IdentStaged(FenceError):
    """``bh_local_ident`` shows up in ``dolt_status`` — it would be committed and pushed."""


def _missing_table(exc: Exception, table: str) -> bool:
    text = str(exc).lower()
    return "not found" in text and table.lower() in text


# =============================================================================================
# Engines
# =============================================================================================


class FenceEngine(Protocol):
    """How one node's Dolt data is reached (embedded CLI or bd's server)."""

    def query(self, sql: str) -> list[dict]: ...

    def execute(self, statements: Sequence[str]) -> None:
        """Run ``statements``, whose results are never read. Raises :class:`SqlFailed`. After a
        failing statement the later ones in the batch may have run (bd's server batch runs
        them), so a writer whose outcome matters verifies it afterwards (install: the guard
        report; ident: ``dolt_status``; the bump: discard on failure).

        The one batch writer that does not verify is the SQL accounts surface over a hive server
        login (``hive_server_capabilities`` -> ``SqlDoltAccounts``: ``create_user(replace=True)``,
        ``grant``, ``revoke``). That is benign: it still raises, so the operator sees the
        failure; each of its statements is a declarative account change a re-run of
        ``hive_forward`` converges on (it re-reads the accounts and grants first, and replaces
        only an account it just saw exist); and the later statements running only moves the
        account toward what was asked (the earlier ones had landed in the per-statement path
        too)."""
        ...

    def commit(self, message: str) -> bool:
        """Commit the working set; ``False`` when there was nothing to commit."""
        ...

    def fetch(self) -> None: ...

    def reset_to_remote(self) -> None: ...

    def reset_hard(self, rev: str) -> None:
        """Abort any open merge, then hard-reset local ``main`` to ``rev`` — the one sanctioned
        rewind (server mode quiesces forwarders first). Raises :class:`SqlFailed`."""
        ...

    def push(self) -> bool:
        """Publish local ``main``, fast-forward only; ``False`` on a non-fast-forward. Holds
        this store's push lock (:func:`_store_push_lock`) around the push."""
        ...

    def push_branch(self, branch: str) -> None:
        """Publish local ``main`` to the remote branch ``branch`` (the orphan divert, bh-4z3oz)
        under this store's push lock. Raises :class:`DataUnreachable` when the push fails."""
        ...

    def execute_session(self, statements: Sequence[str]) -> None:
        """Run ``statements`` in ONE SQL session (session variables persist across them).
        Raises :class:`SqlFailed`; a later statement may still have run (bd's server batch
        does not stop on the first error), so the caller verifies the outcome itself."""
        ...

    @property
    def store(self) -> Path: ...


def _rows(stdout: str) -> list[dict]:
    text = (stdout or "").strip()
    if not text:
        return []
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise SqlFailed(f"unparseable SQL output: {text[:200]}")
    data = json.loads(text[start:])
    rows = data.get("rows", []) if isinstance(data, dict) else data
    return [dict(r) for r in rows or []]


def _output(res: subprocess.CompletedProcess) -> str:
    return f"{res.stdout or ''}{res.stderr or ''}".strip()


#: How :class:`BdServerEngine` joins a batch into one ``bd sql`` argument (``bh-94yupe``).
_BATCH_JOIN = "; "
#: The longest batch text :meth:`BdServerEngine.execute` packs into one ``bd sql`` argument; a
#: full fence install is about 30 KB.
_BATCH_MAX_BYTES = 96 * 1024
#: The longest single argv string Linux accepts (``MAX_ARG_STRLEN``, 128 KiB with its NUL); a
#: longer one fails ``exec`` with ``E2BIG``, so :class:`BdServerEngine` refuses it first. The
#: guard is conservative elsewhere: on non-Linux hosts and 64 KiB-page Linux hosts the real
#: per-argument limit is larger (or absent), so this may refuse a batch ``exec`` would accept.
_ARG_MAX_BYTES = 128 * 1024 - 1
#: The words of a statement :func:`_describe` may show: SQL keywords and bare identifiers.
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _chunks(statements: Sequence[str]) -> list[list[str]]:
    """``statements`` in order, cut into runs whose joined text fits :data:`_BATCH_MAX_BYTES`
    (a single longer statement is a run of its own)."""
    out: list[list[str]] = []
    current: list[str] = []
    size = 0
    for statement in statements:
        extra = len(statement.encode()) + (len(_BATCH_JOIN) if current else 0)
        if current and size + extra > _BATCH_MAX_BYTES:
            out.append(current)
            current, size = [], 0
            extra = len(statement.encode())
        current.append(statement)
        size += extra
    if current:
        out.append(current)
    return out


def _verb(statement: str) -> str:
    """A statement's leading verb and object (``CREATE USER``, ``INSERT INTO issues``,
    ``CALL DOLT_MERGE``): at most three leading bare words, stopping at the first quote,
    paren, operator or variable, so no literal (a password hash, a value) ever shows."""
    words: list[str] = []
    for token in statement.split()[:3]:
        match = _WORD.match(token)
        if match is None:
            break
        words.append(match.group())
        if match.end() != len(token):
            break
    return " ".join(words) or "?"


def _describe(statements: Sequence[str]) -> str:
    """A failed batch, named whole and by verb only: bd ran past the failure, so no one
    statement is to blame, and statement text may carry secrets (``CREATE USER ... AS``)."""
    if len(statements) == 1:
        return f"statement {_verb(statements[0])!r}"
    return (
        f"batch of {len(statements)} statements ({_verb(statements[0])!r} ... "
        f"{_verb(statements[-1])!r}; statements after a failing one may have run)"
    )


def _push_outcome(res: subprocess.CompletedProcess, where: str) -> bool:
    if res.returncode == 0:
        return True
    text = _output(res)
    if any(marker in text.lower() for marker in _NON_FF_MARKERS):
        return False
    raise DataUnreachable(f"push from {where} failed: {text[:400]}")


@contextlib.contextmanager
def _store_push_lock(identity: str):
    """Hold the per-store push lock (``state_push.identity_lock``, bh-8jvrue) around one push
    of the store named ``identity``: the same lock ``Engine.push_state`` holds, so a fence push
    never overlaps another push of that store on this host, whatever branch or ref it targets
    (the remote manifest is per database). Re-entrant: an open-policy publish pushes from
    inside ``Engine.push_state``'s hold. A lock that cannot be taken raises
    :class:`DataUnreachable` with nothing sent.

    ``state_push`` is resolved at the call, as ``engine`` resolves it: it imports
    ``fence_orphan``, which imports this module."""
    state_push = importlib.import_module("beadhive.state_push")
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(state_push.identity_lock(identity))
            held.enter_context(state_push.unrecorded_push(state_push.identity_key(identity)))
        except OSError as exc:
            raise DataUnreachable(
                f"cannot take this store's push lock, so the push did not run: {exc}"
            ) from exc
        yield


class DoltCliEngine:
    """Embedded mode: the Dolt CLI run in ``.beads/embeddeddolt/<db>``."""

    def __init__(
        self,
        db_dir: Path,
        *,
        remote: str = _REMOTE,
        branch: str = _BRANCH,
        env: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        self.db_dir = Path(db_dir)
        self.remote, self.branch = remote, branch
        self.env = dict(env) if env is not None else None
        self.timeout = timeout

    @property
    def store(self) -> Path:
        return self.db_dir

    def _dolt(self, *args: str, text_input: str | None = None) -> subprocess.CompletedProcess:
        try:
            return run(
                ["dolt", *args],
                check=False,
                capture=True,
                cwd=str(self.db_dir),
                env=self.env,
                text_input=text_input,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise SqlFailed(f"dolt {' '.join(args[:2])} timed out after {self.timeout}s") from exc

    def query(self, sql: str) -> list[dict]:
        res = self._dolt("sql", "-r", "json", "-q", sql)
        if res.returncode != 0:
            raise SqlFailed(f"{self.db_dir}: {_output(res)[:400]}")
        return _rows(res.stdout)

    def execute(self, statements: Sequence[str]) -> None:
        if not statements:
            return
        res = self._dolt("sql", text_input=fence_schema.render_script(statements))
        if res.returncode != 0:
            raise SqlFailed(f"{self.db_dir}: {_output(res)[:400]}")

    def commit(self, message: str) -> bool:
        if not self.query("SELECT table_name FROM dolt_status"):
            return False
        for args in (("add", "-A"), ("commit", "-m", message)):
            res = self._dolt(*args)
            if res.returncode != 0:
                raise SqlFailed(f"dolt {args[0]} in {self.db_dir}: {_output(res)[:400]}")
        return True

    def fetch(self) -> None:
        res = self._dolt("fetch", self.remote)
        if res.returncode != 0:
            raise DataUnreachable(f"fetch {self.remote} in {self.db_dir}: {_output(res)[:400]}")

    def reset_to_remote(self) -> None:
        self._dolt("merge", "--abort")  # no-op unless a refused pull left a merge open
        self.fetch()
        res = self._dolt("reset", "--hard", f"{self.remote}/{self.branch}")
        if res.returncode != 0:
            raise DataUnreachable(f"reset to {self.remote}/{self.branch}: {_output(res)[:400]}")

    def reset_hard(self, rev: str) -> None:
        self._dolt("merge", "--abort")  # no-op unless a merge is open
        res = self._dolt("reset", "--hard", rev)
        if res.returncode != 0:
            raise SqlFailed(f"reset --hard {rev} in {self.db_dir}: {_output(res)[:400]}")

    def _push_lock(self):
        """This store's push lock: the database directory IS the store (bh-x1g80e.3)."""
        state_push = importlib.import_module("beadhive.state_push")
        return _store_push_lock(state_push.database_identity(self.db_dir))

    def push(self) -> bool:
        with self._push_lock():
            res = self._dolt("push", self.remote, self.branch)
        return _push_outcome(res, str(self.db_dir))

    def push_branch(self, branch: str) -> None:
        with self._push_lock():
            res = self._dolt("push", self.remote, f"{self.branch}:{branch}")
        if res.returncode != 0:
            raise DataUnreachable(
                f"push {self.branch}:{branch} from {self.db_dir}: {_output(res)[:400]}"
            )

    def execute_session(self, statements: Sequence[str]) -> None:
        self.execute(statements)  # one `dolt sql` process: one session


# =============================================================================================
# The held DB-API session (bh-a0ijl6, opt-in)
# =============================================================================================

#: The opt-in switch: ``1`` (or ``true`` / ``yes`` / ``on``) routes :class:`BdServerEngine`'s
#: SQL over one held PyMySQL session to bd's own server. Default off: unset, the engine is the
#: batched ``bd sql`` path unchanged. An environment switch only, never a config key.
HELD_SESSION_ENV = "BH_FENCE_HELD_SESSION"
_SWITCH_ON = frozenset({"1", "true", "yes", "on"})
#: Connect timeout in seconds for the held session (a loopback connect takes about 5 ms).
_HELD_CONNECT_TIMEOUT = 5
#: bd's shared server's fixed port (``doltserver.DefaultSharedServerPort``).
_SHARED_SERVER_PORT = 3308
#: The statement prefixes ``bd sql`` treats as reads (``cmd/bd/sql.go``). Any other statement is
#: an exec, whose ``--json`` answer is ``rows_affected`` and so no rows; the held session matches.
_READ_PREFIXES = ("SELECT", "EXPLAIN", "PRAGMA", "SHOW", "DESCRIBE", "WITH")
#: A quoted SQL literal: ``'...'`` or ``"..."`` with backslash or doubled-quote escapes.
_LITERAL = re.compile(r"'((?:[^'\\]|\\.|'')*)'|\"((?:[^\"\\]|\\.|\"\")*)\"")
#: MySQL client error codes that mean the connection itself is gone, not the statement.
_CONNECTION_LOST = frozenset({2006, 2013, 2014, 2055})
#: Seconds a connect that failed other than refused (a wrong login, an unknown database, a
#: timeout) keeps the held session off for its database before the next attempt, so such a
#: failure does not cost a connect (up to :data:`_HELD_CONNECT_TIMEOUT`) on every engine call.
#: A refused connect is not backed off: it is immediate, and bd may start the server.
_HELD_BACKOFF = 30.0
#: Go's ``strconv.ParseBool`` true spellings, the ones bd parses its boolean settings with.
_GO_TRUE = frozenset({"1", "t", "T", "TRUE", "true", "True"})


def held_session_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether :data:`HELD_SESSION_ENV` turns the held session on (read on every call)."""
    value = (os.environ if environ is None else environ).get(HELD_SESSION_ENV, "")
    return value.strip().lower() in _SWITCH_ON


@dataclass(frozen=True)
class ServerEndpoint:
    """Where bd's own login reaches the hive's database. The password never shows in
    ``repr`` and is not part of :attr:`key`."""

    host: str
    port: int
    user: str
    database: str
    project_id: str
    password: str = field(default="", repr=False, compare=False)
    #: bd's ``tls=true``: verified TLS, the server's name checked against :attr:`host`, trust
    #: from ``SSL_CERT_FILE`` / ``SSL_CERT_DIR`` in bd's environment, else the system's.
    tls: bool = False
    ca_file: str = ""
    ca_dir: str = ""

    @property
    def key(self) -> tuple:
        return (self.host, self.port, self.user, self.database, self.project_id, self.tls)


def _truthy(value: object) -> bool:
    """bd's reading of a boolean setting (Go ``strconv.ParseBool``; anything else is false). A
    YAML boolean arrives already parsed."""
    if isinstance(value, bool):
        return value
    return str(value) in _GO_TRUE


def _bd_yaml(path: Path) -> dict:
    """The ``dolt`` settings of one bd ``config.yaml`` (nested or dotted keys), or ``{}``."""
    import yaml  # lazy: only an enabled held session reads bd's YAML

    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    nested = data.get("dolt")
    out = dict(nested) if isinstance(nested, dict) else {}
    for key, value in data.items():
        if isinstance(key, str) and key.startswith("dolt."):
            out[key[len("dolt.") :]] = value
    return out


def _read_port(path: Path) -> int:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return 0


def server_endpoint(hive_dir: Path, env: Mapping[str, str]) -> ServerEndpoint | str:
    """bd's own endpoint for ``hive_dir`` under ``env`` (the engine's bd environment), or the
    reason the held session cannot prove it reaches the database bd does.

    Mirrors bd 1.3.4's resolution (``internal/configfile``, ``internal/doltserver``) for the
    cases bh runs: the env overrides, ``.beads/metadata.json``, the port file (the shared
    server's in shared-server mode) and the shared server's fixed port. Whatever it does not
    mirror answers a reason, and the engine keeps to ``bd``: a forwarded checkout, a unix
    socket, a credential command, a bd credentials file, or ``dolt.host`` / ``dolt.port`` in
    bd's ``config.yaml``. The password is bd's own ``BEADS_DOLT_PASSWORD`` (what the forward
    path's broker hands bd); nothing here prints it."""
    hive_dir = Path(hive_dir)
    from . import hive_forward  # lazy: only an enabled held session asks

    if hive_forward.read_marker(hive_dir) is not None:
        return "a forwarded checkout"
    meta = store_locator._read_metadata(hive_dir)
    if env.get("BEADS_DOLT_CREDENTIAL_COMMAND"):
        return "a bd credential command"
    if env.get("BEADS_DOLT_SERVER_SOCKET") or meta.get("dolt_server_socket"):
        return "a unix socket"
    tls_env = env.get("BEADS_DOLT_SERVER_TLS")
    tls = _truthy(tls_env) if tls_env else bool(meta.get("dolt_server_tls"))
    home = Path(env.get("HOME") or Path.home())
    yaml_cfg = _bd_yaml(home / ".config" / "bd" / "config.yaml")
    yaml_cfg.update(_bd_yaml(hive_dir / ".beads" / "config.yaml"))
    if yaml_cfg.get("host") or yaml_cfg.get("port"):
        return "a dolt.host or dolt.port in bd's config.yaml"
    project_id = str(meta.get("project_id") or "")
    if not project_id:
        return "no project_id in .beads/metadata.json to verify the database by"
    password = env.get("BEADS_DOLT_PASSWORD", "")
    if not password:
        creds = env.get("BEADS_CREDENTIALS_FILE") or str(home / ".config" / "beads" / "credentials")
        if Path(creds).exists():
            return "a bd credentials file"
    shared = env.get("BEADS_DOLT_SHARED_SERVER")
    shared_mode = _truthy(shared) if shared else _truthy(yaml_cfg.get("shared-server", ""))
    raw = env.get("BEADS_DOLT_SERVER_PORT", "").strip()
    port = int(raw) if raw.isdigit() else 0
    if not port:
        if shared_mode:
            root = env.get(store_locator.ENV_SHARED_SERVER_DIR)
            server_dir = Path(root).expanduser() if root else home / ".beads" / "shared-server"
            port = _read_port(server_dir / "dolt-server.port")
        else:
            port = _read_port(hive_dir / ".beads" / "dolt-server.port")
    if not port:
        recorded = str(meta.get("dolt_server_port") or "")
        port = int(recorded) if recorded.isdigit() else 0
    if not port and shared_mode:
        port = _SHARED_SERVER_PORT
    if not port:
        return "no server port bd would use is on record"
    host = env.get("BEADS_DOLT_SERVER_HOST") or str(meta.get("dolt_server_host") or "127.0.0.1")
    user = env.get("BEADS_DOLT_SERVER_USER") or str(meta.get("dolt_server_user") or "root")
    database = env.get("BEADS_DOLT_SERVER_DATABASE") or str(meta.get("dolt_database") or "beads")
    return ServerEndpoint(
        host,
        port,
        user,
        database,
        project_id,
        password,
        tls=tls,
        ca_file=env.get("SSL_CERT_FILE", "") if tls else "",
        ca_dir=env.get("SSL_CERT_DIR", "") if tls else "",
    )


def _json_value(value: object) -> object:
    """A PyMySQL value as ``bd sql --json`` renders it (go-sql-driver with ``parseTime``):
    bytes as text, ``DATETIME`` / ``DATE`` as RFC 3339 in UTC, ``DECIMAL`` and ``TIME`` as
    text; ints, floats, strings and NULL unchanged."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dt.date):
        if not isinstance(value, dt.datetime):
            value = dt.datetime(value.year, value.month, value.day)
        if value.tzinfo is not None:
            value = value.astimezone(dt.UTC).replace(tzinfo=None)
        text = value.strftime("%Y-%m-%dT%H:%M:%S")
        if value.microsecond:
            text += f".{value.microsecond:06d}".rstrip("0")
        return text + "Z"
    if isinstance(value, dt.timedelta):
        total = int(value.total_seconds())
        sign, total = ("-", -total) if total < 0 else ("", total)
        return f"{sign}{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"
    return str(value)


def _redact(text: str, statements: Sequence[str]) -> str:
    """``text`` (a server error) with every literal of ``statements`` of 3 characters or more
    replaced, and anything after a syntax error's ``near`` cut: a server echoes statement text
    there, which can carry a credential."""
    for statement in statements:
        for match in _LITERAL.finditer(statement):
            literal = match.group(1) if match.group(1) is not None else match.group(2)
            if literal and len(literal) >= 3:
                text = text.replace(literal, "<literal>")
    cut = re.search(r"\bnear\b", text)
    return text[: cut.start()] + "near <statement text withheld>" if cut else text


class HeldFailed(Exception):
    """A held-session statement or connect failed. ``str()`` is already redacted (verb, error
    code, the server's text without the statements' literals); the driver's exception is never
    chained, so a traceback cannot show it either. ``unsent``: no statement reached the server
    (the connect or its verification failed), so the call may still go through ``bd``.
    ``refused``: the server refused the connect (nothing listens there yet). ``mismatch``:
    another database answered, so the held session never applies to that endpoint."""

    def __init__(
        self,
        message: str,
        *,
        connection_lost: bool = False,
        unsent: bool = False,
        refused: bool = False,
        mismatch: bool = False,
    ):
        super().__init__(message)
        self.connection_lost = connection_lost
        self.unsent = unsent
        self.refused = refused
        self.mismatch = mismatch


def _driver_failure(exc: Exception, statements: Sequence[str]) -> HeldFailed:
    code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else 0
    text = str(exc.args[1]) if len(exc.args) > 1 else type(exc).__name__
    lost = code in _CONNECTION_LOST or type(exc).__name__ == "InterfaceError"
    label = f"Error {code}: " if code else ""
    return HeldFailed(f"{label}{_redact(text, statements)}"[:400], connection_lost=lost)


class HeldSession:
    """One held PyMySQL connection to bd's server as bd's own login, ``autocommit`` on, one
    ``execute`` per statement. Thread-safe (one lock per session). When the connection is
    found gone before a call it opens (and re-verifies) a new one; it never re-runs a
    statement."""

    def __init__(self, endpoint: ServerEndpoint, *, timeout: float = DEFAULT_TIMEOUT, connect=None):
        self.endpoint = endpoint
        self.timeout = timeout
        self._connect_fn = connect
        self._lock = threading.RLock()
        self._conn = None
        #: Verified connections this session opened (the held one and each isolated batch).
        self.connects = 0

    def __repr__(self) -> str:
        e = self.endpoint
        return f"HeldSession({e.user}@{e.host}:{e.port}/{e.database})"

    def _open(self):
        e = self.endpoint
        if self._connect_fn is not None:
            return self._connect_fn(e, self.timeout)
        import pymysql  # lazy: the switch is off by default

        tls = None
        if e.tls:  # as bd's tls=true: verify the chain and the server's name, never downgrade
            import ssl

            tls = ssl.create_default_context(cafile=e.ca_file or None, capath=e.ca_dir or None)
        return pymysql.connect(
            ssl=tls,
            host=e.host,
            port=e.port,
            user=e.user,
            password=e.password,
            database=e.database,
            autocommit=True,
            charset="utf8mb4",
            connect_timeout=_HELD_CONNECT_TIMEOUT,
            read_timeout=self.timeout,
            write_timeout=self.timeout,
        )

    def verified(self):
        """A new connection proven to reach bd's database: ``database()`` and the store's
        ``_project_id`` metadata row must equal what bd's metadata names. Raises
        :class:`HeldFailed` (``connect failed (...)`` carries the error class and code only)."""
        try:
            conn = self._open()
        except Exception as exc:  # noqa: BLE001 — the driver's text is never surfaced
            code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else ""
            cause = getattr(exc, "original_exception", exc)  # PyMySQL keeps the socket error
            raise HeldFailed(
                f"connect failed ({type(exc).__name__} {code})".strip(),
                unsent=True,
                refused=isinstance(cause, ConnectionRefusedError),
            ) from None
        try:
            rows = self._rows(
                conn,
                "SELECT database() AS db, "
                "(SELECT value FROM metadata WHERE `key` = '_project_id') AS pid",
            )
        except HeldFailed as failed:
            self._close(conn)
            raise HeldFailed(f"verifying the database: {failed}", unsent=True) from None
        row = rows[0] if rows else {}
        db, pid = str(row.get("db") or ""), str(row.get("pid") or "")
        if db != self.endpoint.database or pid != self.endpoint.project_id:
            self._close(conn)
            raise HeldFailed(
                "the server's database is not the one bd's metadata names",
                unsent=True,
                mismatch=True,
            )
        self.connects += 1
        return conn

    @staticmethod
    def _close(conn) -> None:
        with contextlib.suppress(Exception):
            conn.close()

    def _live(self):
        conn = self._conn
        if conn is not None:
            try:
                conn.ping(reconnect=False)
            except Exception:  # noqa: BLE001 — gone: drop it and open a verified new one
                self._close(conn)
                conn = self._conn = None
        if conn is None:
            conn = self._conn = _verified_or_backoff(self)
        return conn

    def _rows(self, conn, sql: str) -> list[dict]:
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                if not sql.lstrip().upper().startswith(_READ_PREFIXES):
                    return []
                names = [d[0] for d in (cur.description or ())]
                return [
                    {n: _json_value(v) for n, v in zip(names, row, strict=False)}
                    for row in cur.fetchall()
                ]
        except Exception as exc:  # noqa: BLE001 — redacted, never chained
            raise _driver_failure(exc, [sql]) from None

    def _drop_if_lost(self, failed: HeldFailed) -> None:
        if failed.connection_lost and self._conn is not None:
            self._close(self._conn)
            self._conn = None

    def query(self, sql: str) -> list[dict]:
        with self._lock:
            conn = self._live()
            try:
                return self._rows(conn, sql)
            except HeldFailed as failed:
                self._drop_if_lost(failed)
                raise

    def run(self, statements: Sequence[str]) -> None:
        """Each statement in order on the held connection. Stops at the first failure (the
        later ones are not run) and raises :class:`HeldFailed` naming it by index and verb."""
        if not statements:
            return
        with self._lock:
            try:
                self._run_on(self._live(), statements)
            except HeldFailed as failed:
                self._drop_if_lost(failed)
                raise

    def run_isolated(self, statements: Sequence[str]) -> None:
        """:meth:`run` on a verified connection of its own, closed afterwards: the statements
        share one SQL session (``SET @x`` persists across them), and nothing they set
        (``@@autocommit``, ``dolt_force_transaction_commit``) leaks into the held one."""
        if not statements:
            return
        conn = _verified_or_backoff(self)
        try:
            self._run_on(conn, statements)
        finally:
            self._close(conn)

    @staticmethod
    def _run_on(conn, statements: Sequence[str]) -> None:
        for index, statement in enumerate(statements, 1):
            try:
                with conn.cursor() as cur:
                    cur.execute(statement)
            except Exception as exc:  # noqa: BLE001 — redacted, never chained
                failed = _driver_failure(exc, statements)
                where = f"statement {_verb(statement)!r}"
                if len(statements) > 1:
                    where = (
                        f"statement {index} of {len(statements)} ({_verb(statement)!r}; "
                        "the later ones were not run)"
                    )
                raise HeldFailed(
                    f"{where}: {failed}", connection_lost=failed.connection_lost
                ) from None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._close(self._conn)
                self._conn = None


#: ``(pid, endpoint key) -> session``: one held session per bd database per process, shared by
#: every :class:`BdServerEngine` that reaches it and by the daemon's ``hive.sync`` read.
_held_sessions: dict[tuple, HeldSession] = {}
#: ``(pid, endpoint key) -> reason`` for an endpoint whose server answered as another
#: database: checked once, then the engines keep to ``bd`` for it.
_held_refused: dict[tuple, str] = {}
#: ``(pid, endpoint key) -> (monotonic deadline, reason)``: a connect failed other than
#: refused; the held session stays off for that database until the deadline.
_held_backoff: dict[tuple, tuple[float, str]] = {}
#: ``(hive_dir, reason)`` pairs already logged: a long-lived process logs each reason once.
_held_logged: set[tuple[str, str]] = set()
#: Guards the maps above only: never held across a connect or any other network I/O.
_held_lock = threading.Lock()
#: The backoff's clock (tests replace it).
_monotonic = time.monotonic


def _backed_off(key: tuple) -> str:
    """The reason ``key``'s held session is backed off now, or ``""``."""
    with _held_lock:
        until, reason = _held_backoff.get(key, (0.0, ""))
        if reason and _monotonic() < until:
            return reason
        _held_backoff.pop(key, None)
        return ""


def _verified_or_backoff(session: HeldSession):
    """``session.verified()``, unless its database is backed off (raises an unsent
    :class:`HeldFailed` without connecting); a failure other than refused or another database
    answering starts a backoff of :data:`_HELD_BACKOFF` seconds."""
    key = (os.getpid(), session.endpoint.key)
    reason = _backed_off(key)
    if reason:
        raise HeldFailed(f"{reason} (retrying after a backoff)", unsent=True)
    try:
        return session.verified()
    except HeldFailed as failed:
        if not (failed.refused or failed.mismatch):
            with _held_lock:
                _held_backoff[key] = (_monotonic() + _HELD_BACKOFF, str(failed))
        raise


def _note_off(hive_dir: Path, reason: str) -> None:
    key = (str(hive_dir), reason)
    with _held_lock:
        if key in _held_logged:
            return
        _held_logged.add(key)
    log.get_logger(__name__).info(
        "fence_held_session_off", hive_dir=str(hive_dir), reason=reason, using="bd sql"
    )


def held_session_for(
    hive_dir: Path,
    env: Mapping[str, str] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    connect=None,
) -> HeldSession | None:
    """This process's held session to ``hive_dir``'s bd database, opened and verified on first
    use; ``None`` when the switch is off or bd's endpoint cannot be proven (the reason is
    logged once, value-free). ``env`` is the bd environment (default: this process's).
    ``connect(endpoint, timeout)`` replaces PyMySQL's connect (tests)."""
    if not held_session_enabled():
        return None
    hive_dir = Path(hive_dir)
    endpoint = server_endpoint(hive_dir, os.environ if env is None else env)
    if isinstance(endpoint, str):
        _note_off(hive_dir, endpoint)
        return None
    key = (os.getpid(), endpoint.key)
    with _held_lock:
        refused = _held_refused.get(key)
        session = _held_sessions.get(key)
    if refused is not None:
        _note_off(hive_dir, refused)
        return None
    if session is not None:
        return session
    # connect and verify outside the lock: one hung server never stalls another hive's first use
    fresh = HeldSession(endpoint, timeout=timeout, connect=connect)
    try:
        conn = _verified_or_backoff(fresh)
    except HeldFailed as failed:
        if failed.mismatch:
            with _held_lock:
                _held_refused[key] = str(failed)  # another database answered: checked once
        _note_off(hive_dir, str(failed))
        return None
    with _held_lock:
        session = _held_sessions.get(key)
        if session is None:
            fresh._conn = conn
            session = _held_sessions[key] = fresh
            conn = None
    if conn is not None:  # another thread's session won the race: keep that one
        HeldSession._close(conn)
    return session


def reset_held_sessions() -> None:
    """Close and forget every held session of this process (tests; a process at shutdown).
    A session a forked parent opened is forgotten, never closed: its socket is the parent's."""
    with _held_lock:
        for (pid, _), session in list(_held_sessions.items()):
            if pid == os.getpid():
                session.close()
        _held_sessions.clear()
        _held_refused.clear()
        _held_backoff.clear()
        _held_logged.clear()


def held_query(hive_dir: Path, sql: str) -> list[dict] | None:
    """``sql``'s rows over ``hive_dir``'s held session, the one its fence engines share (the
    host daemon's ``hive.sync`` read), or ``None`` when no held session applies there (switch
    off, not server mode, endpoint unproven). Raises :class:`SqlFailed` when the read fails."""
    if not held_session_enabled():
        return None
    engine = engine_for(Path(hive_dir))
    if not isinstance(engine, BdServerEngine) or engine.held_session() is None:
        return None
    return engine.query(sql)


#: :meth:`BdServerEngine._over_held`'s answer when the call goes through ``bd`` instead.
_VIA_BD = object()
#: bd's global flag that opens the store read-only (:attr:`BdServerEngine.readonly_reads`).
_READONLY_FLAG = "--readonly"


class BdServerEngine:
    """Server mode: statements through bd's ``dolt sql-server`` (``bd sql``), commits by
    ``bd dolt commit``.

    With :data:`HELD_SESSION_ENV` on (bh-a0ijl6) every SQL method (:meth:`query`,
    :meth:`execute`, :meth:`execute_session`, :meth:`fetch`, :meth:`reset_hard`,
    :meth:`push_branch`) goes over the process's :class:`HeldSession` to the same database
    instead of a ``bd sql`` process; :meth:`commit` and :meth:`push` stay ``bd dolt commit`` /
    ``bd dolt push`` (bd's ``fsck`` runs before a push). Where the held session cannot prove
    bd's endpoint (:func:`server_endpoint`), the engine keeps to ``bd sql``."""

    def __init__(
        self,
        hive_dir: Path,
        *,
        remote: str = _REMOTE,
        branch: str = _BRANCH,
        env: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        db_dir: Path | None = None,
        readonly_reads: bool = False,
    ):
        self.hive_dir = Path(hive_dir)
        self.remote, self.branch = remote, branch
        self.env = dict(env) if env is not None else None
        self.timeout = timeout
        self._db_dir = db_dir
        self.readonly_reads = readonly_reads
        self._held: HeldSession | None = None

    @property
    def store(self) -> Path:
        return self._db_dir if self._db_dir is not None else self.hive_dir

    def held_session(self) -> HeldSession | None:
        """The held session this engine's SQL goes over, or ``None`` (switch off, or bd's
        endpoint unproven: then every method is the ``bd sql`` path)."""
        if not held_session_enabled():
            return None
        if self._held is None:
            self._held = held_session_for(self.hive_dir, self.env, timeout=self.timeout)
        return self._held

    def _over_held(self, call, *, error: type[Exception] = SqlFailed, where: str = ""):
        """``call(session)`` over the held session, or :data:`_VIA_BD` when there is none, or
        when it could not connect before sending anything (bd may start the server; this call
        goes through ``bd``). A statement failure raises ``error``, redacted, never chained."""
        held = self.held_session()
        if held is None:
            return _VIA_BD
        try:
            return call(held)
        except HeldFailed as failed:
            if failed.unsent:
                _note_off(self.hive_dir, str(failed))
                return _VIA_BD
            raise error(f"{where or self.hive_dir}: {failed}") from None

    def _bd(self, *args: str) -> subprocess.CompletedProcess:
        """``bd -C <hive> <args>``.

        bd-seam-justified: the fence adapter sits below guard/host_adopt in the import graph
        (the write guard consults it), and :mod:`beadhive.bd` imports :mod:`beadhive.guard`, so
        routing through the high-level bd adapter would close that graph into a cycle."""
        try:
            return run(
                ["bd", "-C", str(self.hive_dir), *args],
                check=False,
                capture=True,
                env=self.env,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            verb = args[1:] if args[:1] == (_READONLY_FLAG,) else args
            what = "sql" if verb[:1] == ("sql",) else " ".join(verb[:2])  # never statement text
            raise SqlFailed(f"bd {what} timed out after {self.timeout}s") from exc

    def query(self, sql: str) -> list[dict]:
        """``sql``'s rows. With :attr:`readonly_reads` (:func:`read_only`) a ``bd --readonly
        sql`` first: it skips bd's read-write startup and answers the same rows (measured
        0.24 s against 1.8 s per call, bd 1.3.4, bh-6kjvwd). A non-zero exit there (a bd that
        refuses ``--readonly`` on its route included) falls back to the plain ``bd sql`` call,
        so a failed read's error is always that call's."""
        rows = self._over_held(lambda held: held.query(sql))
        if rows is not _VIA_BD:
            return rows
        if self.readonly_reads:
            res = self._bd(_READONLY_FLAG, "sql", "--json", sql)
            if res.returncode == 0:
                return _rows(res.stdout)
        res = self._bd("sql", "--json", sql)
        if res.returncode != 0:
            raise SqlFailed(f"{self.hive_dir}: {_output(res)[:400]}")
        return _rows(res.stdout)

    def execute(self, statements: Sequence[str]) -> None:
        """One ``bd sql`` call per batch, the statements joined by ``;`` (``bh-94yupe``).

        bd 1.3.4 / Dolt 2.7 parse the joined text statement by statement on one connection and
        keep trigger and procedure bodies intact (``bh-jdidwg`` §9, pinned by the fence canary).
        bd does NOT stop at a failing statement: it exits non-zero, but the statements after
        the failure may have run. So this raises :class:`SqlFailed` naming the whole batch (by
        verb, never literals), and a caller that needs to know what landed verifies it (see
        :meth:`FenceEngine.execute`). Never put a statement whose result is read here: bd prints
        only the first result set. A batch longer than :data:`_BATCH_MAX_BYTES` is split into
        consecutive calls; every call is size-checked before the first is sent, so a statement
        over the argv limit anywhere in ``statements`` raises with nothing sent.

        Over the held session: one ``execute`` per statement, stopping at the first failure
        (the later ones are not run), so :class:`SqlFailed` names that statement by verb."""
        if self._over_held(lambda held: held.run(statements)) is not _VIA_BD:
            return
        chunks = _chunks(statements)
        for chunk in chunks:
            self._refuse_oversize(chunk)
        for chunk in chunks:
            self._batch(chunk)

    def _refuse_oversize(self, statements: Sequence[str]) -> None:
        """Raise :class:`SqlFailed` (never ``OSError``) if ``statements`` joined into one
        ``bd sql`` argument exceed :data:`_ARG_MAX_BYTES`: callers catch only
        :class:`SqlFailed`, and the caller has not sent anything yet."""
        size = len(_BATCH_JOIN.join(statements).encode())
        if size > _ARG_MAX_BYTES:
            raise SqlFailed(
                f"{self.hive_dir}: {_describe(statements)} is {size} bytes, over the "
                f"{_ARG_MAX_BYTES}-byte argv limit; nothing was sent"
            )

    def _batch(self, statements: Sequence[str]) -> None:
        """One ``bd sql`` call. Raises :class:`SqlFailed` (never ``OSError``) for a batch over
        the argv limit, sending nothing."""
        if not statements:
            return
        self._refuse_oversize(statements)
        text = _BATCH_JOIN.join(statements)
        try:
            res = self._bd("sql", text)
        except OSError as exc:  # argv + environment together over ARG_MAX
            if exc.errno != errno.E2BIG:
                raise
            raise SqlFailed(f"{self.hive_dir}: {_describe(statements)}: not sent: {exc}") from exc
        if res.returncode != 0:
            raise SqlFailed(f"{self.hive_dir}: {_describe(statements)}: {_output(res)[:400]}")

    def commit(self, message: str) -> bool:
        if not self.query("SELECT table_name FROM dolt_status"):
            return False
        res = self._bd("dolt", "commit", "-m", message)
        if res.returncode != 0:
            raise SqlFailed(f"bd dolt commit in {self.hive_dir}: {_output(res)[:400]}")
        return True

    def fetch(self) -> None:
        statement = f"CALL DOLT_FETCH({quote(self.remote)})"
        where = f"fetch {self.remote} via {self.hive_dir}"
        held = self._over_held(lambda s: s.run([statement]), error=DataUnreachable, where=where)
        if held is not _VIA_BD:
            return
        res = self._bd("sql", f"CALL DOLT_FETCH({quote(self.remote)})")
        if res.returncode != 0:
            raise DataUnreachable(f"fetch {self.remote} via {self.hive_dir}: {_output(res)[:400]}")

    def login(self) -> str:
        """bd's own login on the server (``BEADS_DOLT_SERVER_USER``, else the persisted
        ``dolt_server_user``, else ``root``): never a forwarder."""
        env = self.env if self.env is not None else os.environ
        user = env.get("BEADS_DOLT_SERVER_USER", "") or store_locator.server_user(self.hive_dir)
        return user or "root"

    def reset_to_remote(self) -> None:
        """Fetch, then ``DOLT_RESET --hard`` to the remote head. Every forwarder session on the
        server is killed first (bh-g7dlo, ``bh-uhx2r`` E5): an in-flight forwarded transaction
        is then refused instead of acknowledged and silently dropped by the reset."""
        self.fetch()
        try:
            self.reset_hard(f"{self.remote}/{self.branch}")
        except SqlFailed as exc:
            raise DataUnreachable(str(exc)) from exc

    def reset_hard(self, rev: str) -> None:
        """Kill forwarder sessions (``quiesce_before_reset``), abort any open merge, then
        ``DOLT_RESET --hard`` to ``rev``."""
        from . import hive_forward  # lazy: the forward path is only consulted on a reset

        hive_forward.quiesce_before_reset(self, login=self.login(), logger=log.get_logger(__name__))
        merging = self.query("SELECT is_merging FROM dolt_merge_status")
        is_merging = merging and str(merging[0].get("is_merging")).lower() in {"1", "true"}
        abort, reset = "CALL DOLT_MERGE('--abort')", f"CALL DOLT_RESET('--hard', {quote(rev)})"

        def abort_quietly(held: HeldSession) -> None:
            try:
                held.run([abort])
            except HeldFailed as failed:  # as bd's abort: its outcome is the reset's to decide
                if failed.unsent:
                    raise

        if is_merging and self._over_held(abort_quietly) is _VIA_BD:
            self._bd("sql", abort)
        where = f"reset to {rev} via {self.hive_dir}"
        if self._over_held(lambda held: held.run([reset]), where=where) is not _VIA_BD:
            return
        res = self._bd("sql", reset)
        if res.returncode != 0:
            raise SqlFailed(f"reset to {rev} via {self.hive_dir}: {_output(res)[:400]}")

    def _push_lock(self):
        """This store's push lock, keyed by the hive's store exactly as ``Engine.push_state``
        keys it (shared-server data dir + database), never by the hive clone (bh-x1g80e.3)."""
        state_push = importlib.import_module("beadhive.state_push")
        return _store_push_lock(state_push.store_identity(self.hive_dir))

    def push(self) -> bool:
        named = ["--remote", self.remote] if self.remote != _REMOTE else []
        with self._push_lock():
            res = self._bd("dolt", "push", *named)
        return _push_outcome(res, str(self.hive_dir))

    def push_branch(self, branch: str) -> None:
        refspec = quote(f"{self.branch}:{branch}")
        where = f"push {self.branch}:{branch} via {self.hive_dir}"
        with self._push_lock():
            statement = f"CALL DOLT_PUSH({quote(self.remote)}, {refspec})"
            held = self._over_held(lambda s: s.run([statement]), error=DataUnreachable, where=where)
            if held is not _VIA_BD:
                return
            res = self._bd("sql", f"CALL DOLT_PUSH({quote(self.remote)}, {refspec})")
        if res.returncode != 0:
            raise DataUnreachable(
                f"push {self.branch}:{branch} via {self.hive_dir}: {_output(res)[:400]}"
            )

    def execute_session(self, statements: Sequence[str]) -> None:
        """One ``bd sql`` call with the statements joined by ``;``: bd runs them on one
        connection, so session variables persist across them. bd does not stop at a failing
        statement (the later ones may have run), so the caller must verify the result. Never
        split: a session batch past the argv limit raises :class:`SqlFailed` with nothing sent,
        rather than run in two sessions.

        Over the held session: a verified connection of the batch's own, closed afterwards
        (:meth:`HeldSession.run_isolated`), stopping at the first failure."""
        if self._over_held(lambda held: held.run_isolated(statements)) is not _VIA_BD:
            return
        self._batch(statements)


# =============================================================================================
# The node
# =============================================================================================


@dataclass(frozen=True)
class GuardReport:
    """Which ``bh_*`` triggers (and the guard procedure) one node carries, against the set its
    schema calls for: ``tables`` are the :data:`~beadhive.fence_schema.GUARDED_IF_PRESENT`
    tables the node has (none on a schema v66 store)."""

    present: frozenset[str]
    procedure: bool
    tables: frozenset[str] = frozenset()

    @property
    def expected(self) -> tuple[str, ...]:
        return tuple(fence_schema.trigger_names(self.tables))

    @property
    def expected_count(self) -> int:
        """How many ``bh_*`` triggers this node's schema calls for (44 on v66, 56 on v74)."""
        return len(self.expected)

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(n for n in self.expected if n not in self.present)

    @property
    def extra(self) -> tuple[str, ...]:
        return tuple(sorted(self.present - set(self.expected)))

    @property
    def count(self) -> int:
        """Expected triggers present (an unknown ``bh_*`` trigger never makes up for one)."""
        return self.expected_count - len(self.missing)

    @property
    def total(self) -> int:
        """Every ``bh_*`` trigger on the node."""
        return len(self.present)

    @property
    def complete(self) -> bool:
        return self.procedure and not self.missing

    def describe(self) -> str:
        head = f"{self.count} of {self.expected_count} bh_* triggers installed"
        extra = []
        if not self.procedure:
            extra.append(f"no {fence_schema.GUARD_PROCEDURE}() procedure")
        if self.missing:
            extra.append("missing " + ", ".join(self.missing[:6]))
        if self.extra:
            extra.append("unexpected " + ", ".join(self.extra[:6]))
        return head + (f" ({'; '.join(extra)})" if extra else "")


@dataclass(frozen=True)
class InstallReport:
    #: True when this install created the fence (seeded ``bh_writer``); False on a re-install.
    seeded: bool
    #: True when the install produced a commit (False: nothing changed).
    committed: bool
    writer: WriterRow
    guard: GuardReport


class FenceNode:
    """One node's copy of a hive's data, through one :class:`FenceEngine`."""

    def __init__(self, engine: FenceEngine, *, remote: str = _REMOTE, branch: str = _BRANCH):
        self.engine = engine
        self.remote, self.branch = remote, branch
        self._fence: DoltHiveFence | None = None

    @property
    def fence(self) -> DoltHiveFence:
        """The port's Dolt ``HiveFence`` over this node's engine (built on first use)."""
        if self._fence is None:
            from .hq_storage_composition import dolt_hive_fence

            self._fence = dolt_hive_fence(self.engine, remote=self.remote, branch=self.branch)
        return self._fence

    def __repr__(self) -> str:
        return f"FenceNode({type(self.engine).__name__} {self.engine.store})"

    # ---- beadhive_hq_storage.CapabilityHost + fence_audit.AuditReader --------------------

    def capability(self, kind: type[C]) -> C | None:
        """The Dolt-only capabilities (``DoltHistory``, ``DoltMerge``) of :attr:`fence`, over
        this node's engine, remote and branch (bh-3kl1k)."""
        return self.fence.capability(kind)

    def query(self, sql: str) -> list[dict]:
        return self.engine.query(sql)

    def fetch(self) -> None:
        self.engine.fetch()

    # ---- reads ---------------------------------------------------------------------------

    def is_cut_over(self) -> bool:
        """Whether local ``main``'s working data carries ``bh_writer``."""
        rows = self.query(
            "SELECT COUNT(*) AS n FROM information_schema.tables "
            "WHERE table_schema = database() AND table_name = 'bh_writer'"
        )
        return bool(rows and int(next(iter(rows[0].values())) or 0))

    def _writer(self, suffix: str = "") -> WriterRow | None:
        try:
            rows = self.query(f"SELECT frame, epoch, revision FROM bh_writer{suffix} WHERE id = 1")
        except SqlFailed as exc:
            if _missing_table(exc, "bh_writer"):
                return None
            raise
        if not rows:
            return None
        row = rows[0]
        return WriterRow(str(row["frame"]), int(row["epoch"]), str(row.get("revision") or ""))

    def present_tables(self) -> frozenset[str]:
        """The :data:`~beadhive.fence_schema.GUARDED_IF_PRESENT` tables this node's store has."""
        return fence_schema.present_tables(self.query(fence_schema.PRESENT_TABLES_QUERY))

    def guard_report(self) -> GuardReport:
        rows = self.query(
            "SELECT trigger_name FROM information_schema.triggers WHERE trigger_schema = database()"
        )
        present = frozenset(
            str(next(iter(r.values())))
            for r in rows
            if str(next(iter(r.values()), "")).startswith("bh_")
        )
        procs = self.query(
            "SELECT routine_name FROM information_schema.routines "
            f"WHERE routine_schema = database() AND routine_name = "
            f"{quote(fence_schema.GUARD_PROCEDURE)}"
        )
        return GuardReport(present=present, procedure=bool(procs), tables=self.present_tables())

    def require_writer_ready(self) -> GuardReport:
        """The guard check a node must pass before it acts as writer (condition 9)."""
        report = self.guard_report()
        if not report.complete:
            raise GuardIncomplete(
                f"refusing to act as writer: {report.describe()} — re-run the fence install "
                "on this node (on the writer: `bh hive fence repair <hive>`)"
            )
        return report

    def ident(self) -> tuple[str, str] | None:
        """This node's ``(frame, role)`` from ``bh_local_ident``, or ``None`` when unprovisioned."""
        try:
            rows = self.query(f"SELECT frame, role FROM {LOCAL_IDENT_TABLE} WHERE id = 1")
        except SqlFailed as exc:
            if _missing_table(exc, LOCAL_IDENT_TABLE):
                return None
            raise
        return (str(rows[0]["frame"]), str(rows[0]["role"])) if rows else None

    def ignore_committed(self) -> bool:
        """Whether ``dolt_ignore`` carries ``bh_local_%`` as ignored, committed on ``HEAD``
        and still in the working set."""
        where = f"WHERE pattern = {quote(IGNORE_PATTERN)}"
        try:
            head = self.query(f"SELECT ignored FROM dolt_ignore AS OF 'HEAD' {where}")
            working = self.query(f"SELECT ignored FROM dolt_ignore {where}")
        except SqlFailed as exc:
            if _missing_table(exc, "dolt_ignore"):
                return False
            raise

        def on(rows: list[dict]) -> bool:
            return bool(rows) and str(rows[0].get("ignored")).lower() in ("1", "true")

        return on(head) and on(working)

    def staged_local_tables(self) -> list[str]:
        """``bh_local_*`` tables ``dolt_status`` lists (must always be empty)."""
        rows = self.query("SELECT table_name FROM dolt_status")
        return sorted(
            {
                str(r["table_name"])
                for r in rows
                if str(r.get("table_name", "")).startswith("bh_local_")
            }
        )

    # ---- install + provisioning ----------------------------------------------------------

    def install(
        self,
        writer: str,
        epoch: int,
        *,
        revision: str | None = None,
        message: str = INSTALL_COMMIT_MESSAGE,
        seed_extra: Sequence[str] = (),
    ) -> InstallReport:
        """Install (or re-install) the fence and guard on this node, in the composed order, and
        commit it. Not pushed: publishing is the caller's step.

        Idempotent: the tables are created only if absent and never dropped; the seed rows
        (``writer`` at ``epoch``, a fresh revision, the ``adopt-<epoch>`` sentinel) are written
        only when this node has no ``bh_writer`` yet; the procedure and every trigger are
        drop-then-create. A re-install ignores ``writer`` / ``epoch`` — only adopt moves the
        writer. Run it on a node synced to the remote head: seeding a node that merely lags a
        remote that is already cut over forks the fence.

        A drop-then-create leaves a moment without that trigger, so re-install a writer while
        it is quiet. Raises :class:`GuardIncomplete` when the install did not leave every
        ``bh_*`` trigger the store's tables call for (44 on v66, 56 on v74) and the procedure in
        place. The guarded set is read from the store first: re-running the install on a node
        bd 1.4 migrated adds the v74 tables' triggers.

        ``seed_extra`` statements ride the SAME commit, after the install, only when this call
        seeds (the per-hive cutover's ``cutover-<epoch>`` sentinel, ``bh-32379`` C3); a
        re-install ignores them like it ignores ``writer`` / ``epoch``."""
        current = self._writer()
        seed = None
        if current is None:
            fresh = revision or writer_adopt.fresh_revision(writer, int(epoch))
            seed = (writer, int(epoch), fresh)
        statements = fence_schema.install_statements(seed, self.present_tables())
        if seed is not None:
            statements += list(seed_extra)
        self.engine.execute(statements)
        committed = self.engine.commit(message)
        report = self.require_writer_ready()
        row = self._writer()
        if row is None:  # pragma: no cover - the install just created it
            raise FenceError("install left no bh_writer row")
        return InstallReport(seeded=seed is not None, committed=committed, writer=row, guard=report)

    def provision_ident(self, frame: str, role: str = "replica") -> None:
        """Give this node its identity row (``dolt_ignore``'d: never committed or pushed).

        Refuses (:class:`IdentNotIgnored`) unless the ``bh_local_%`` ignore row is committed on
        ``HEAD`` — before that, the new table would show in ``dolt_status`` and the next
        ``commit -A`` would publish it. Refuses (:class:`IdentStaged`) if the table shows in
        ``dolt_status`` anyway. Do this right after the node joins, before any bd write
        (``bh-sieai`` E6); until then the guard fails closed on ``main``."""
        if not self.ignore_committed():
            raise IdentNotIgnored(
                f"refusing to provision {LOCAL_IDENT_TABLE}: the dolt_ignore row "
                f"'{IGNORE_PATTERN}' is not committed on HEAD of {self.engine.store} — install "
                "and commit the fence (or pull it) first"
            )
        self.engine.execute(fence_schema.ident_statements(frame, role))
        staged = self.staged_local_tables()
        if staged:
            raise IdentStaged(
                f"{', '.join(staged)} shows in dolt_status on {self.engine.store}: it would be "
                "committed and pushed — check dolt_ignore before any commit"
            )

    # ---- beadhive_hq_storage.HiveFence ------------------------------------------------------

    def sync_to_remote(self) -> SyncReport:
        """Make local ``main`` exactly the remote head (the adapter's fetch, count, hard reset).
        Raises :class:`~beadhive.writer_adopt.DataUnreachable` — also the port's
        ``StorageUnavailable`` — naming the engine's failure."""
        try:
            return self.fence.sync_to_remote()
        except StorageUnavailable as exc:
            raise DataUnreachable(writer_adopt.unavailable_detail(exc)) from exc

    def writer(self) -> WriterRow | None:
        return self._writer()

    def remote_writer(self) -> WriterRow | None:
        self.engine.fetch()
        return self._writer(f" AS OF {quote(f'{self.remote}/{self.branch}')}")

    def epoch_floor(self) -> EpochFloor:
        """``history_max`` is ``DoltHistory.history_max_epoch`` on local ``main`` (one row per
        commit of ``dolt_history_bh_writer``, never ``dolt_diff``)."""
        from beadhive_hq_storage_dolt import DoltHistory

        writer = self._writer()
        history = require_capability(self, DoltHistory)
        return EpochFloor(
            history_max=history.history_max_epoch(),
            writer=None if writer is None else writer.epoch,
        )

    def guard_conformance(self) -> PortGuardReport:
        return self.fence.guard_conformance()

    def commit_bump(self, bump: BumpRequest) -> BumpOutcome:
        return self.fence.commit_bump(bump)

    def push(self) -> Outcome:
        return self.fence.push()

    def lookup_bump(self, frame: str, epoch: int, *, operation: OperationId) -> LookupOutcome:
        return self.fence.lookup_bump(frame, epoch, operation=operation)

    # ---- fence schema steps of the per-hive cutover and rollback (bh-oarxp) ---------------

    def drop_ident(self) -> bool:
        """Drop this node's ``bh_local_ident`` (rollback R5); ``True`` when it had one."""
        had = self.ident() is not None
        self.engine.execute(fence_schema.drop_ident_statements())
        return had

    def guard_check(self) -> str | None:
        """``None`` when this node's guard accepts it as the writer (``CALL bh_guard_check()``,
        which reads and writes nothing else), else the refusal."""
        try:
            self.engine.execute([f"CALL {fence_schema.GUARD_PROCEDURE}()"])
        except SqlFailed as exc:
            return str(exc)
        return None

    def uninstall(self, message: str) -> bool:
        """Drop every trigger, the procedure and the fence tables (keeping the ``dolt_ignore``
        row) and commit that as ``message`` -- rollback R3, one commit. ``False`` when there was
        nothing to drop. Not pushed."""
        self.engine.execute(fence_schema.rollback_statements())
        return self.engine.commit(message)

    # ---- failover_reclaim.ReclaimData ----------------------------------------------------

    def config_rows(self) -> dict[str, str]:
        rows = self.query("SELECT `key` AS k, `value` AS v FROM config WHERE `key` LIKE 'bh.%'")
        return {str(r["k"]): str(r["v"]) for r in rows}

    def claims(self) -> list:
        from .failover_reclaim import Claim  # lazy: reclaim is only needed on a failover adopt

        rows = self.query(
            "SELECT i.id AS id, i.assignee AS assignee, l.label AS label FROM issues i "
            "LEFT JOIN labels l ON l.issue_id = i.id WHERE i.status = 'in_progress'"
        )
        by: dict[str, tuple[str, set[str]]] = {}
        for r in rows:
            assignee, labels = by.setdefault(str(r["id"]), (str(r.get("assignee") or ""), set()))
            if r.get("label"):
                labels.add(str(r["label"]))
        return [Claim(bead, a, frozenset(labels)) for bead, (a, labels) in sorted(by.items())]


# =============================================================================================
# Locating a hive's store, and the data switch
# =============================================================================================


def engine_for(
    hive_dir: Path, *, remote: str = _REMOTE, env: Mapping[str, str] | None = None
) -> FenceEngine | None:
    """The engine for ``hive_dir``'s store per bd's own persisted mode, or ``None`` when the
    mode is unknown or the store is not on this host. Filesystem facts only, no subprocess.
    ``remote`` / ``env`` are passed to the engine (defaults: ``origin``, the process env)."""
    hive_dir = Path(hive_dir)
    mode = store_locator.dolt_mode(hive_dir)
    if mode == "embedded":
        db = store_locator.embedded_database_dir(hive_dir)
        return DoltCliEngine(db, remote=remote, env=env) if (db / ".dolt").is_dir() else None
    if mode == "server":
        db = store_locator.database_dir(hive_dir)
        return BdServerEngine(
            hive_dir, remote=remote, env=env, db_dir=db if (db / ".dolt").is_dir() else None
        )
    return None


def read_only(node: FenceNode) -> FenceNode:
    """``node`` for a caller that only reads and fetches (``bh doctor``'s writer-fence
    section): a server-mode node's reads go through ``bd --readonly sql``
    (:attr:`BdServerEngine.readonly_reads`). Any other node is returned as is."""
    engine = node.engine
    if not isinstance(engine, BdServerEngine) or engine.readonly_reads:
        return node
    reader = BdServerEngine(
        engine.hive_dir,
        remote=engine.remote,
        branch=engine.branch,
        env=engine.env,
        timeout=engine.timeout,
        db_dir=engine._db_dir,
        readonly_reads=True,
    )
    return FenceNode(reader, remote=node.remote, branch=node.branch)


def node_for(hive_dir: Path) -> FenceNode | None:
    """A :class:`FenceNode` for ``hive_dir`` whether or not it is cut over (no probe)."""
    engine = engine_for(hive_dir)
    return FenceNode(engine) if engine is not None else None


#: ``store -> (fingerprint, cut_over)`` for the current process, and the stores ever seen cut
#: over (a later failing probe on one of those keeps the adapter, so it fails CLOSED there).
_probes: dict[str, tuple[tuple, bool]] = {}
_seen_cut_over: set[str] = set()


def reset_probe_cache() -> None:
    """Forget every memoised probe (tests; a long-lived process after an operator cutover)."""
    _probes.clear()
    _seen_cut_over.clear()
    _ident_checked.clear()


def _fingerprint(store: Path) -> tuple | None:
    """A cheap fingerprint of a Dolt store's data: the ``manifest`` bytes plus ``(name, size)``
    of every ``.dolt/noms`` entry. Every write appends to the chunk journal (or rewrites the
    manifest / adds a table file), so it moves; a READ does not. Never mtimes: Dolt touches
    ``manifest`` and the journal on every open, read-only queries included (measured, 2.3.5),
    so an mtime key would re-probe on every call."""
    noms = Path(store) / ".dolt" / "noms"
    try:
        manifest = (noms / "manifest").read_bytes()
        with os.scandir(noms) as entries:
            sizes = tuple(sorted((e.name, e.stat().st_size) for e in entries))
    except OSError:
        return None
    return (manifest, sizes)


def resolve_cut_over(prefix: str, hive_dir: Path) -> FenceNode | None:
    """The product :data:`~beadhive.host_adopt.FenceDataResolver`: a :class:`FenceNode` for a
    hive whose local data carries ``bh_writer``, else ``None`` (legacy, today's behaviour).

    Never raises. A failing probe answers ``None`` unless this process has already seen the
    store cut over — then it answers the node, whose own reads fail closed."""
    node = node_for(hive_dir)
    if node is None:
        return None
    key = str(node.engine.store)
    stamp = _fingerprint(node.engine.store)
    cached = _probes.get(key)
    if stamp is not None and cached is not None and cached[0] == stamp:
        return node if cached[1] else None
    try:
        cut_over = node.is_cut_over()
    except Exception as exc:  # noqa: BLE001 — a probe failure must never break a legacy hive
        log.get_logger(__name__).warning(
            "fence_data_probe_failed",
            hive_prefix=prefix,
            store=key,
            error=str(exc)[:300],
            reason=(
                "could not read whether the hive's data carries bh_writer; "
                + (
                    "it was seen cut over, so the adapter stays (fails closed)"
                    if key in _seen_cut_over
                    else "treating it as legacy (today's behaviour)"
                )
            ),
        )
        return node if key in _seen_cut_over else None
    if stamp is not None:
        _probes[key] = (stamp, cut_over)
    if cut_over:
        _seen_cut_over.add(key)
        return node
    _seen_cut_over.discard(key)
    return None


#: Checkouts whose replica identity this process already settled (provisioned, present, or a
#: legacy hive with nothing to provision): checked once, so a verb's later writes pay nothing.
_ident_checked: set[str] = set()


def _this_frame() -> str:
    from . import host  # lazy: host identity is only needed when a replica lacks its row

    try:
        return host.host_id()
    except FileNotFoundError:
        return ""


def ensure_replica_ident(
    hive_dir: Path, *, frame: str | None = None, role: str = "replica"
) -> str | None:
    """Provision a pulled replica's node-local ``bh_local_ident`` on demand (bh-7yuny,
    bh-0tjiq). ``None`` when the checkout may go ahead; otherwise an actionable refusal.

    The identity table is ``dolt_ignore``'d (``bh_local_%``), so a replica that pulled a
    cut-over hive never receives it, and every guarded write then fails inside the guard
    trigger with ``Error 1146: table not found: bh_local_ident``. Cutover's C6 provisioned it
    only through the hidden ``bh hive fence cutover`` verb, which needs this host's HQ clone and
    runtime context; an operator-only host has neither. Here it needs only the hive's own data
    and this host's frame id (``host.yaml``, or ``frame``).

    The row names this host as a ``replica``, which keeps the guard's verdict exact: the trigger
    now refuses the write BY NAME ("not the bh_writer") instead of by a missing table. It never
    makes a replica writable. A frame the data already names as ``bh_writer`` is refused rather
    than provisioned: a writer's identity comes from its cutover or adopt, never on demand.

    `role` is ``branch`` for a non-primary replica writing under the ``open`` write policy
    (bh-sxhnq): the guard then accepts its writes to its OWN ``main``, which bh publishes only to
    ``refs/dolt/frame/<id>`` (:mod:`beadhive.write_policy_publish`). A present row of this
    frame with the other role is switched — so a replica whose hive leaves ``open`` is refused
    by name again on its next write — but a row naming the writer is never touched.

    Legacy hives (no ``bh_writer`` in the local data) and stores bh cannot open answer ``None``
    with nothing written. Each checkout is settled once per process and role
    (:func:`reset_probe_cache` forgets it)."""
    if role not in fence_schema.ROLES:
        raise ValueError(f"unknown guard role {role!r} (expected one of {fence_schema.ROLES})")
    key = f"{Path(hive_dir).absolute()}\0{role}"
    if key in _ident_checked:
        return None
    node = resolve_cut_over("", Path(hive_dir))
    if node is None:
        _ident_checked.add(key)
        return None
    try:
        present = node.ident()
        writer = node.writer() if present is None or present[1] != role else None
    except FenceError:
        # The identity table is there but unreadable in this shape (an older or foreign table),
        # or the store cannot be read at all: not this probe's call to make. bd runs and its own
        # guard and errors decide; a missing table is the only thing provisioned here.
        present, writer = ("", role), None
    if present is not None and present[1] == role:
        _ident_checked.add(key)
        return None
    if present is not None:
        return _switch_role(node, key, present, role, writer)
    try:
        me = _this_frame() if frame is None else frame
        if not me:
            return (
                f"{hive_dir}: this replica has no {LOCAL_IDENT_TABLE} and this host has no frame "
                f"identity to provision it with — run `bh config init` (it mints host.yaml)"
            )
        if writer is not None and writer.frame == me:
            return (
                f"{hive_dir}: the hive's data names this frame ({me}) as bh_writer at epoch "
                f"{writer.epoch}, but its {LOCAL_IDENT_TABLE} is missing. A writer's identity "
                "comes from its cutover or adopt, never on demand: re-run `bh hive fence "
                "cutover` or `bh host adopt` on this frame"
            )
        node.provision_ident(me, role)
    except FenceError as exc:
        return f"cannot provision this replica's {LOCAL_IDENT_TABLE}: {exc}"
    _ident_checked.add(key)
    log.get_logger(__name__).info(
        "replica_ident_provisioned",
        store=str(node.engine.store),
        frame=me,
        role=role,
        writer=writer.frame if writer is not None else "",
    )
    return None


def _switch_role(node: FenceNode, key: str, present, role: str, writer) -> str | None:
    """Switch this frame's present ``bh_local_ident`` row to `role` (``replica`` <-> ``branch``).
    Never for the writer's own row, and never for a row naming another frame."""
    me = _this_frame()
    frame = present[0]
    if writer is not None and writer.frame == frame:
        _ident_checked.add(key)
        return None  # the writer writes main as itself; its role is not this policy's to change
    if not me or frame != me:
        if role == "replica":
            _ident_checked.add(key)
            return None  # as before: a present row is bd's guard's to judge, never widened here
        return (
            f"this replica's {LOCAL_IDENT_TABLE} names {frame!r}, not this frame "
            f"({me or 'no frame identity'}): refusing to change its guard role"
        )
    try:
        node.provision_ident(me, role)
    except FenceError as exc:
        return f"cannot set this replica's {LOCAL_IDENT_TABLE} role to {role}: {exc}"
    _ident_checked.add(key)
    log.get_logger(__name__).info(
        "replica_ident_role_switched", store=str(node.engine.store), frame=me, role=role
    )
    return None


def register() -> None:
    """Register :func:`resolve_cut_over` as :mod:`beadhive.fence_data_port`'s default resolver.

    Idempotent; runs at import. Process entrypoints that can reach the guard, lease or adopt
    paths call it once before use, so the product adapter is in place in every bh process."""
    fence_data_port.register_default_resolver(resolve_cut_over)


register()
