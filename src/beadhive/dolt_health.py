"""Store-engine health — is the dolt engine a hive depends on UP, and is its schema READABLE.

Two probes that arrived independently and now live together. Keep the distinction in mind when
editing: they answer different questions, over different transports, on different timescales.

  LIVENESS (bh-areg.3)   Is the dolt SERVER a hive is configured for actually accepting
                         connections? Opens a real socket to host:port. Sub-second, no
                         subprocess.
  SCHEMA VERSION (bh-wnly)  What migration version is this store at, and what does the local bd
                         binary support? Shells out to `dolt`/`bd sql`. Seconds, cached.

## Liveness (bh-areg.3)

Embedded mode has no liveness question at all: the engine runs in-process, so if `bd` runs, the
engine runs. A server (bd's owned/shared/external modes) can be down, wedged, on the wrong
port, or belong to a different user — and before this module NOTHING in bh reported that.

Immediate scope is mode (a) only, per `docs/design/dolt-server-mode-adr.md`: bd spawns ONE
shared `dolt sql-server` per host, at the fixed default port 3308
(`doltserver.DefaultSharedServerPort`), bind address 127.0.0.1 unless overridden by bd's OWN
`BEADS_DOLT_SERVER_HOST` / `BEADS_DOLT_SERVER_PORT` env vars. Owned mode (an OS-ephemeral port
per project) and external/remote mode ((c)-local / (c)-remote, filed as `bh-z41i` / `bh-3mik`,
both explicitly downstream of mode (a) shipping) are NOT handled here — a hive whose persisted
`dolt_mode` is `"server"` is *assumed* to be mode (a), which is correct for every hive this
fleet's own migration (`bh-areg.4`) can produce today. Revisit that assumption the moment owned
or external adoption lands.

Constraint (bh-areg.3's NOTES, operator direction 2026-08-03) — probe the ENDPOINT, never a
bd-reported PID: bh-u562.1 finding 9 measured `bd dolt status --json` reporting
`"pid": 0, "running": false` for a LIVE external server that was answering real queries, and
`safety._bd_dolt_mode()` (which reads that same JSON) was independently found unreliable
outside the modes bd itself spawned. A raw connection to host:port behaves identically under
mode (a), (c)-local and (c)-remote; asking bd for a PID does not. So the liveness probe opens a
real socket — it never shells out to `bd dolt status`.

Note the MySQL packet framing in `probe_endpoint`: the protocol-version byte is the 5th byte on
the wire, behind a 4-byte header (3-byte little-endian payload length + 1-byte sequence
number), NOT the first. Reading byte 0 rejects every real server. That bug shipped once and was
caught only by probing a live server; the fixtures in `tests/test_dolt_health.py` now emit
spec-correct framing so the suite cannot pass over it again.

## Schema version (bh-wnly)

A bd binary REFUSES to open a store whose schema is newer than it supports ("database is at
v59, binary knows up to v53"). That is a hard failure at open time, after the operator has
already committed to the operation. These probes make it a preflight instead.

TWO DECOYS, both measured, neither usable — do not "simplify" onto either:
  `bd dolt status --json` -> `schema_version`   is `cmd/bd/output.go`'s `JSONSchemaVersion`,
                                                a hardcoded `1` describing the CLI's JSON
                                                envelope. It never varies.
  `bd migrate --inspect` -> `schema_version`    is `GetLocalMetadata(ctx, "bd_version")`, the bd
                                                RELEASE STRING (e.g. "HEAD-af076b6").
The real integer lives only in the store's own `schema_migrations` table, which is what
`SCHEMA_MIGRATIONS_QUERY` reads — matching bd's own `internal/storage/schema/schema.go`
`CurrentVersion`.

`bd sql --json` and `dolt ... sql -r json` return DIFFERENT shapes for the same query — a bare
array `[{"max_version": 59}]` versus a `{"rows": [...]}` envelope. `_parse_max_version` accepts
both; a parser that handled only the envelope silently returned None for every server-mode
hive, which is the fleet's chosen mode.

No new `DoltConfig` key is added by either half: bd already owns the mode/endpoint declaration
(`BEADS_DOLT_SHARED_SERVER` / `BEADS_DOLT_SERVER_HOST` / `_PORT`, or the persisted `dolt_mode`
in `.beads/metadata.json`); this module only ever reads what is already there.

Store PATHS are not this module's to derive: `store_locator` owns them, and the schema probes
below call `store_locator.embedded_database_dir` for the per-database directory `dolt
--data-dir` needs. This module briefly carried its own `embedded_store_dir` that returned that
per-database path while `store_locator.embedded_store_dir` returned its parent — same name, one
directory apart, silently interchangeable (`bh-z9h7`). Don't re-derive a store path here.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import os
import re
import shlex
import socket
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import bd_version, config, fleet, store_locator
from .run import ChildTimeout, bounded, ps_argv, run

# bd's own shared-server defaults (internal/doltserver/doltserver.go) — read-only CONSTANTS
# mirrored here, never a bh config choice. A hive never picks these; bd does.
DEFAULT_SHARED_SERVER_HOST = "127.0.0.1"
DEFAULT_SHARED_SERVER_PORT = 3308  # doltserver.DefaultSharedServerPort

# bd's own env vars (internal/configfile/configfile.go, internal/doltserver/doltserver.go) —
# read-only detection of what bd itself already reads, not a bh config surface.
ENV_SHARED_SERVER = "BEADS_DOLT_SHARED_SERVER"
ENV_SERVER_HOST = "BEADS_DOLT_SERVER_HOST"
ENV_SERVER_PORT = "BEADS_DOLT_SERVER_PORT"

# MySQL wire protocol: every packet, the initial handshake included, is prefixed with a 4-byte
# header — a 3-byte little-endian payload length, then a 1-byte sequence number — BEFORE the
# payload begins. The protocol-version byte is the first byte of the *payload*, i.e. the 5th
# byte on the wire (index 4), not the 1st. Confirmed against a real `dolt sql-server` handshake:
#   4a 00 00 00 0a 38 2e 30 2e 33 33 00 ...
#   ^^ byte 0 = 0x4a (length header)      ^^ byte 4 = 0x0a (the actual protocol version)
# Checking it distinguishes "a dolt/MySQL server answered" from "SOME service answered" (an
# unrelated listener parked on the probed port) without needing credentials, matching the
# "wrong-port" acceptance condition — but only once the header is skipped.
_MYSQL_PROTOCOL_V10 = 0x0A
_MYSQL_HEADER_LEN = 4  # 3-byte payload length + 1-byte sequence number
_MYSQL_PROTOCOL_VERSION_OFFSET = 4  # first payload byte == 5th byte on the wire

DEFAULT_PROBE_TIMEOUT = 2.0  # seconds — a local loopback connect; generous, still bounded


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of an endpoint connection probe.

    ``reachable`` is True only when a TCP connect succeeded AND the protocol-version byte —
    the 5th byte on the wire, past the 4-byte packet header (see ``_MYSQL_HEADER_LEN``) — looked
    like a MySQL-protocol handshake. A bare TCP accept is not enough to trust: a wrong port
    pointed at an unrelated listening service would otherwise read as "up" (see module
    docstring's "wrong-port" acceptance condition).
    """

    reachable: bool
    detail: str


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    """Read exactly *n* bytes, looping on short reads — ``recv`` may return fewer bytes than
    requested even on a healthy connection. Returns whatever was read (possibly < *n*) if the
    peer closes early; the caller treats a short buffer as a legible probe failure, not an
    ``IndexError``."""
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


def probe_endpoint(host: str, port: int, *, timeout: float = DEFAULT_PROBE_TIMEOUT) -> ProbeResult:
    """Endpoint-based liveness probe: connect to *host*:*port* and read past the 4-byte MySQL
    packet header to the protocol-version byte.

    Never trusts a bd-reported PID (bh-u562.1 finding 9; this bead's own NOTES constraint 1).
    Read-only and side-effect-free: no auth attempted, no query sent, nothing written.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            greeting = _recv_exact(sock, _MYSQL_PROTOCOL_VERSION_OFFSET + 1)
    except TimeoutError:
        return ProbeResult(False, f"{host}:{port} timed out after {timeout:g}s")
    except ConnectionRefusedError:
        return ProbeResult(False, f"{host}:{port} refused the connection — nothing listening")
    except OSError as exc:
        return ProbeResult(False, f"{host}:{port} unreachable — {exc}")
    if not greeting:
        return ProbeResult(False, f"{host}:{port} accepted the connection but sent nothing back")
    if len(greeting) <= _MYSQL_PROTOCOL_VERSION_OFFSET:
        return ProbeResult(
            False,
            f"{host}:{port} accepted the connection but closed before sending a full MySQL "
            f"packet header ({len(greeting)} byte(s) received) — not a MySQL/dolt server",
        )
    if greeting[_MYSQL_PROTOCOL_VERSION_OFFSET] != _MYSQL_PROTOCOL_V10:
        return ProbeResult(
            False,
            f"{host}:{port} answered, but not with a MySQL/dolt protocol handshake — wrong "
            "port, or a different service is listening there",
        )
    return ProbeResult(True, f"{host}:{port} reachable")


def server_endpoint() -> tuple[str, int]:
    """Host/port bd's mode-(a) shared server actually binds: bd's own env override
    (`BEADS_DOLT_SERVER_HOST` / `_PORT`) if set — exactly bd's own resolution order — else
    the fixed shared-mode default (127.0.0.1:3308)."""
    host = os.environ.get(ENV_SERVER_HOST) or DEFAULT_SHARED_SERVER_HOST
    port_raw = os.environ.get(ENV_SERVER_PORT)
    if port_raw:
        try:
            return host, int(port_raw)
        except ValueError:
            pass
    return host, DEFAULT_SHARED_SERVER_PORT


def probe_shared_server(*, timeout: float = DEFAULT_PROBE_TIMEOUT) -> ProbeResult:
    """Convenience: probe mode (a)'s shared-server endpoint (``server_endpoint()``)."""
    host, port = server_endpoint()
    return probe_endpoint(host, port, timeout=timeout)


def shared_server_env_active() -> bool:
    """True iff THIS process's environment turns bd's shared-server mode on for this
    invocation — mirrors bd's own `doltserver.IsSharedServerMode()` env-var check
    (`BEADS_DOLT_SHARED_SERVER` = "1" or "true", case-insensitive)."""
    v = os.environ.get(ENV_SHARED_SERVER, "")
    return v == "1" or v.strip().lower() == "true"


def mismatch_reason(hive_dir: Path) -> str | None:
    """Non-``None`` only when this run's active engine mode disagrees with what's persisted in
    ``hive_dir``'s ``.beads/metadata.json`` — i.e. shared-server mode is active for this
    process, but the committed metadata still pins `dolt_mode: "embedded"`.

    Mirrors bd's own `main.go:warnSharedServerEmbeddedMismatch`: bd's env wins for THIS
    invocation regardless of the committed metadata.json, and bd never rewrites that file to
    match, so the drift persists silently until an operator notices (or `bh doctor` says so —
    bd's own warning only fires on a live `bd` invocation an operator happens to be watching)."""
    if store_locator.dolt_mode(hive_dir) != "embedded":
        return None
    if not shared_server_env_active():
        return None
    return (
        f"shared-server mode is active ({ENV_SHARED_SERVER}) but "
        f'{hive_dir}/.beads/metadata.json pins dolt_mode="embedded" — bd uses the shared '
        'server for this run anyway; commit dolt_mode="server" to metadata.json to make '
        f"that durable, or unset {ENV_SHARED_SERVER} to stay embedded"
    )


# The one SQL query this whole module exists to run — see the module docstring's trap section.
# Aliased explicitly (not `SELECT MAX(version)`) so the JSON row key is stable across dolt
# versions rather than depending on dolt's own default column-naming convention.
SCHEMA_MIGRATIONS_QUERY = "SELECT MAX(version) AS max_version FROM schema_migrations"

DEFAULT_SCHEMA_PROBE_TIMEOUT = 15.0  # seconds — a local dolt/bd subprocess, no network involved
SCRATCH_INIT_TIMEOUT = 30.0  # seconds — a throwaway `bd init` used only to learn LatestVersion()
MAX_REPOSITORY_METADATA_BYTES = 1_048_576
_DOLT_MANIFEST = re.compile(rb"[1-9][0-9]*:__DOLT__(?::[0-9a-v]{32}){4}:[0-9]+(?:\n)?")

_LOCAL_VERSION_CACHE_FILENAME = "bd-schema-version.json"


@dataclass(frozen=True)
class SchemaProbeResult:
    """Outcome of a raw schema-version probe. ``version`` is the true migration-count integer
    (see module docstring) or ``None`` when it could not be determined; ``detail`` explains
    either the value's provenance or, on failure, why not — never blank."""

    version: int | None
    detail: str
    metadata_valid: bool | None = None
    reason_code: str | None = None


#: bd's own prefix for a non-fatal advisory printed to stderr (e.g. "Warning: <dir> has
#: permissions 0755 ..."). A probe must not read this as "the command failed" — bd emits it
#: on an otherwise-successful run, and a probe that treats it as fatal produces a confident
#: wrong answer (SchemaProbeResult(version=None, ...)) that then silently blanks the fleet
#: (`hive_schema.refresh` writes nothing for a `None` probe — see that module's docstring).
_BD_WARNING_PREFIX = "Warning:"


def _non_warning_lines(text: str) -> list[str]:
    """*text*'s lines with bd's own ``Warning:``-prefixed advisories removed — what is left is
    the part of stderr that might actually explain a real failure."""
    return [
        line
        for line in (text or "").strip().splitlines()
        if not line.strip().startswith(_BD_WARNING_PREFIX)
    ]


def _probe_failure(res, *, tool: str, target) -> SchemaProbeResult:
    """Build the `SchemaProbeResult` for a nonzero exit, once stdout has already failed to
    parse (see call sites): the exit CODE is the real failure signal (bd's own docstring
    already established stderr content is a proxy that can lie — see the module docstring's
    "TWO DECOYS" section for the same lesson applied elsewhere), so a nonzero code with only a
    `Warning:` line on stderr still counts as failed HERE — the caller only reaches this helper
    once the optimistic stdout-parse (the actual fix for bh-j50yv) has already come up empty.
    Prefers a non-`Warning:` stderr line for the DETAIL string when one exists, so a real error
    sharing the subprocess with a harmless advisory isn't buried behind it; when stderr is
    ALL warning (or empty), there's nothing else to report and the fallback quotes bd's own
    output (warning included) rather than the uninformative default `f"{tool} failed"`."""
    non_warning = _non_warning_lines(res.stderr)
    detail_source = (
        "\n".join(non_warning) if non_warning else (res.stderr or res.stdout or f"{tool} failed")
    )
    detail = detail_source.strip().splitlines()[:1]
    return SchemaProbeResult(None, f"{tool} against {target} failed: {' '.join(detail)}")


def _parse_max_version(stdout: str) -> int | None:
    """Extract the first row's ``max_version`` from either of TWO real, DIFFERENT shapes the two
    tools this module shells out to actually produce for the identical query — confirmed by
    review against a live server-mode hive (`github/briancripe/testfoo`), not assumed:

      * `dolt ... sql -r json` (the embedded-mode path) wraps rows in an envelope:
        ``{"rows": [{"max_version": 59}]}``.
      * `bd sql --json` (the server-mode path) returns a BARE JSON array, no envelope at all:
        ``[{"max_version": 59}]``. Treating this as a shape mismatch (returning `None`) was a
        real bug this bead's own review caught: `_scratch_probe_local_version`/
        `probe_embedded_schema_version` only ever hit the first shape, so a test double built
        from that same call site encoded the mistaken assumption into
        `probe_server_schema_version`'s own test rather than catching it.

    Returns ``None`` on any OTHER shape mismatch — a probe that can't parse its own tool's
    output must report "unknown", never guess."""
    try:
        data = json.loads(stdout or "")
    except ValueError:
        return None
    if isinstance(data, dict):
        rows = data.get("rows")
    elif isinstance(data, list):
        rows = data
    else:
        return None
    if not isinstance(rows, list) or not rows:
        return None
    row = rows[0]
    if not isinstance(row, dict):
        return None
    value = row.get("max_version")
    return value if isinstance(value, int) else None


# ---- embedded mode: query the on-disk Dolt data directory directly --------------------------


class _EmbeddedMetadataFailure(RuntimeError):
    def __init__(self, reason_code: str, detail: str) -> None:
        self.reason_code = reason_code
        self.detail = detail
        super().__init__(reason_code)


def _metadata_os_failure(error: OSError) -> _EmbeddedMetadataFailure:
    if error.errno == errno.ENOENT:
        return _EmbeddedMetadataFailure(
            "dolt_embedded_metadata_missing",
            "embedded Dolt repository metadata is incomplete",
        )
    if error.errno in {errno.ELOOP, errno.ENOTDIR}:
        return _EmbeddedMetadataFailure(
            "dolt_embedded_metadata_invalid",
            "embedded Dolt repository metadata path is invalid",
        )
    return _EmbeddedMetadataFailure(
        "dolt_embedded_metadata_unavailable",
        "embedded Dolt repository metadata is unavailable",
    )


def _directory_flags() -> int:
    return os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW


def _check_directory_descriptor(fd: int) -> None:
    metadata = os.fstat(fd)
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or not metadata.st_mode & 0o444
        or not metadata.st_mode & 0o111
    ):
        raise _EmbeddedMetadataFailure(
            "dolt_embedded_metadata_unavailable",
            "embedded Dolt repository metadata directory is unavailable",
        )


def _open_directory_path_no_follow(path: Path) -> int:
    absolute = path.absolute()
    current = os.open(os.sep, _directory_flags())
    try:
        _check_directory_descriptor(current)
        for component in absolute.parts[1:]:
            try:
                child = os.open(component, _directory_flags(), dir_fd=current)
            except OSError as error:
                raise _metadata_os_failure(error) from error
            os.close(current)
            current = child
            _check_directory_descriptor(current)
        return current
    except BaseException:
        os.close(current)
        raise


def _open_child_directory_no_follow(parent: int, name: str) -> int:
    try:
        child = os.open(name, _directory_flags(), dir_fd=parent)
    except OSError as error:
        raise _metadata_os_failure(error) from error
    try:
        _check_directory_descriptor(child)
        return child
    except BaseException:
        os.close(child)
        raise


def _read_regular_metadata_no_follow(parent: int, name: str) -> bytes:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        raise _metadata_os_failure(error) from error
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_invalid",
                "embedded Dolt repository metadata file is invalid",
            )
        if before.st_nlink != 1:
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_multiply_linked",
                "embedded Dolt repository metadata file has multiple names",
            )
        if not before.st_mode & 0o444:
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_unavailable",
                "embedded Dolt repository metadata file is unreadable",
            )
        if not 0 < before.st_size <= MAX_REPOSITORY_METADATA_BYTES:
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_invalid",
                "embedded Dolt repository metadata file has an invalid size",
            )
        chunks: list[bytes] = []
        remaining = MAX_REPOSITORY_METADATA_BYTES + 1
        while remaining:
            chunk = os.read(fd, min(remaining, 65_536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        value = b"".join(chunks)
        after = os.fstat(fd)
        if after.st_nlink != 1:
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_multiply_linked",
                "embedded Dolt repository metadata file has multiple names",
            )
        stable = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_nlink,
        ) == (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_nlink,
        )
        if not stable or len(value) != before.st_size:
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_unavailable",
                "embedded Dolt repository metadata changed while observed",
            )
        return value
    except OSError as error:
        raise _metadata_os_failure(error) from error
    finally:
        os.close(fd)


def _probe_embedded_metadata(db_dir: Path, *, metadata_root: str) -> SchemaProbeResult:
    database_fd: int | None = None
    dolt_fd: int | None = None
    noms_fd: int | None = None
    try:
        database_fd = _open_directory_path_no_follow(db_dir)
        dolt_fd = _open_child_directory_no_follow(database_fd, metadata_root)
        noms_fd = _open_child_directory_no_follow(dolt_fd, "noms")
        state_raw = _read_regular_metadata_no_follow(dolt_fd, "repo_state.json")
        manifest_raw = _read_regular_metadata_no_follow(noms_fd, "manifest")
        try:
            state = json.loads(state_raw)
        except (UnicodeDecodeError, ValueError) as error:
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_invalid",
                "embedded Dolt repository state is invalid",
            ) from error
        if (
            not isinstance(state, dict)
            or not isinstance(state.get("head"), str)
            or not state["head"]
            or any(
                not isinstance(state.get(key), dict) for key in ("branches", "remotes", "backups")
            )
            or _DOLT_MANIFEST.fullmatch(manifest_raw) is None
        ):
            raise _EmbeddedMetadataFailure(
                "dolt_embedded_metadata_invalid",
                "embedded Dolt repository metadata is invalid",
            )
    except _EmbeddedMetadataFailure as error:
        return SchemaProbeResult(None, error.detail, False, error.reason_code)
    finally:
        for fd in (noms_fd, dolt_fd, database_fd):
            if fd is not None:
                os.close(fd)
    return SchemaProbeResult(None, "embedded Dolt repository metadata is valid", True, None)


def probe_embedded_schema_version(
    db_dir: Path,
    *,
    timeout: float = DEFAULT_SCHEMA_PROBE_TIMEOUT,
    metadata_only: bool = False,
    env: Mapping[str, str] | None = None,
) -> SchemaProbeResult:
    """The real migration version for an embedded-mode store, queried directly via the ``dolt``
    CLI against ``db_dir`` — bypassing bd's embedded-mode ``bd sql`` refusal entirely, since the
    refusal is bd's own gate, not Dolt's (see module docstring finding 3). Read-only: a bare
    ``SELECT`` against an existing store; verified (this bead) to leave ``dolt_status`` empty
    afterward — nothing is staged or committed by running it.

    ``env``, when given, is the EXACT environment for the ``dolt`` child (no gap-fills) — the
    scratch probe passes its scrubbed one (`scratch_probe_env`)."""
    if metadata_only:
        return _probe_embedded_metadata(db_dir, metadata_root=".dolt")
    dolt_dir = db_dir / ".dolt"
    try:
        dolt_stat = dolt_dir.lstat()
    except FileNotFoundError:
        return SchemaProbeResult(
            None,
            f"{db_dir} is not a Dolt data directory (no .dolt/)",
            None,
            None,
        )
    except OSError:
        return SchemaProbeResult(
            None,
            "embedded Dolt repository metadata is unavailable",
            None,
            None,
        )
    if stat.S_ISLNK(dolt_stat.st_mode) or not stat.S_ISDIR(dolt_stat.st_mode):
        return SchemaProbeResult(
            None,
            "embedded Dolt repository metadata root is invalid",
            None,
            None,
        )
    env_kw: dict = {} if env is None else {"env": dict(env), "exact_env": True}
    res = run(
        ["dolt", "--data-dir", str(db_dir), "sql", "-q", SCHEMA_MIGRATIONS_QUERY, "-r", "json"],
        check=False,
        capture=True,
        timeout=timeout,
        **env_kw,
    )
    version = _parse_max_version(res.stdout)
    if version is not None:
        # A real row parsed off stdout even though the exit code (or a stray warning) below
        # might say otherwise — bd/dolt can print a non-fatal `Warning:` and still answer the
        # query correctly (bh-j50yv). The data on stdout is the stronger signal.
        return SchemaProbeResult(version, f"read directly from {db_dir}/schema_migrations")
    if res.returncode != 0:
        return _probe_failure(res, tool="dolt sql", target=db_dir)
    return SchemaProbeResult(None, f"could not parse a schema_migrations row from {db_dir}")


# ---- server modes (owned/shared/external): `bd sql` over the live connection ----------------


def probe_server_schema_version(
    hive_dir: Path, *, timeout: float = DEFAULT_SCHEMA_PROBE_TIMEOUT, store_behind: bool = False
) -> SchemaProbeResult:
    """The real migration version for a server-mode (owned/shared/external) hive, via
    ``bd sql --json`` — the SQL path `bd` itself refuses only for embedded mode (measured:
    embedded is the specific one that errors with "'bd sql' is not yet supported in embedded
    mode"), so it is the natural fit here.

    UNVERIFIED against a live server-mode store as of this bead: no registered hive in this
    fleet runs owned/shared/external mode yet (`docs/design/dolt-server-mode-adr.md`'s
    migration is `bh-areg`'s own separate, not-yet-landed work), and this bead's own
    instructions forbid touching the one real shared-server hive that exists
    (`github/briancripe/testfoo`, port 3308). Best-effort and defensive by construction: any
    unexpected shape parses to ``None`` rather than raising, so an unverified assumption here
    can degrade to "unknown" but never to a wrong number.

    ``store_behind`` also reads the store's schema out of a NEWER bd's refusal to open an older
    store (:data:`_SKEW_STORE_BEHIND`). Off by default, so a caller that records or fingerprints a
    version still gets "unknown" from a store this bd cannot open.

    bd-seam-justified: dolt_health is below fleet/metadata/route/bd in the legacy import graph;
    importing the high-level bd adapter here closes that graph into a cycle.
    """
    res = run(
        ["bd", "-C", str(hive_dir), "sql", "-q", SCHEMA_MIGRATIONS_QUERY, "--json"],
        check=False,
        capture=True,
        timeout=timeout,
    )
    version = _parse_max_version(res.stdout)
    if version is not None:
        # See probe_embedded_schema_version's identical guard: a `Warning:` on stderr (e.g. the
        # `.beads` permissions advisory, bh-j50yv's actual repro) is not a failed probe when
        # the query answer parsed off stdout regardless.
        return SchemaProbeResult(version, f"read via `bd sql` against {hive_dir}")
    skewed = _skew_store_version(res.stdout, res.stderr)
    if skewed is not None:
        return SchemaProbeResult(skewed, f"read from bd's own schema-skew refusal at {hive_dir}")
    behind = _SKEW_STORE_BEHIND.search(f"{res.stderr}\n{res.stdout}") if store_behind else None
    if behind and res.returncode != 0:
        version = int(next(group for group in behind.groups() if group))
        return SchemaProbeResult(version, f"read from bd's own refusal to open {hive_dir}")
    if res.returncode != 0:
        return _probe_failure(res, tool="bd sql", target=hive_dir)
    return SchemaProbeResult(None, f"could not parse a schema_migrations row from {hive_dir}")


#: What a bd that is OLDER than a store says instead of answering (measured: bd 1.3.4 against a
#: bd 1.4.0 store, JSON on stderr; the text form is the same sentence). The refusal happens when
#: the store is opened, so ``bd sql`` cannot read ``schema_migrations`` through that bd, yet the
#: refusal itself states the store's schema. The reverse wording (``database is at v66, binary
#: expects v74``: a NEWER bd on an old store) is not matched here: it names the older store,
#: which only :data:`_SKEW_STORE_BEHIND`'s callers ask for.
_SKEW_STORE_AHEAD = re.compile(r"database is at v(\d+), binary knows up to v\d+")


#: What a bd that is NEWER than a store says instead of answering (measured: bd 1.4.0 and 1.4.2
#: against a bd 1.3.4 store). Four wordings: a read; ``bd sql --json``; a write; and, when the store
#: has a remote bd cannot judge, the remote-migrate gate (its JSON escapes ``>`` as ``\u003e``).
_SKEW_STORE_BEHIND = re.compile(
    r"database is at v(\d+), binary expects v\d+"
    r"|database schema is at v(\d+); this bd requires v\d+"
    r"|database is at schema v(\d+); this bd release uses schema v\d+"
    r"|schema migrations to a remote-backed database \(v(\d+) -(?:>|\\u003e) v\d+\)"
)


def _skew_store_version(*streams: str | None) -> int | None:
    """The store's schema version out of a ``schema version mismatch`` refusal, else ``None``."""
    for text in streams:
        match = _SKEW_STORE_AHEAD.search(text or "")
        if match:
            return int(match.group(1))
    return None


# ---- mode dispatch ---------------------------------------------------------------------------

# Modes `bd dolt status --json`'s "mode" key reports that mean "a live SQL server, query it over
# the connection" rather than "an on-disk embedded store, query the data dir directly". Mirrors
# bh-u562.1 finding 9's shape table: shared reports "external"; owned/local-external report no
# "mode" key at all (both handled by the `is not "embedded"` fallback in `probe_raw_schema_version`
# below, not enumerated here, since bd's own mode string is unreliable for those two — same
# finding).
_EMBEDDED_MODE = "embedded"


def probe_raw_schema_version(
    hive_dir: Path, *, dolt_mode: str | None, timeout: float = DEFAULT_SCHEMA_PROBE_TIMEOUT
) -> SchemaProbeResult:
    """Dispatch to the embedded-direct or server-`bd sql` probe by `dolt_mode` (as reported by
    `safety._bd_dolt_mode`, the mechanism this bead's branch has available — `bh-areg.1`'s more
    precise `store_locator.dolt_mode` supersedes it once that epic lands). `dolt_mode=None`
    (bd could not report a mode at all) is treated as embedded-shaped: measured (bh-u562.1
    finding 9) that owned and local-external modes ALSO report no "mode" key, and probing the
    on-disk directory is harmless (it just won't exist) when the guess is wrong."""
    if dolt_mode is None or dolt_mode == _EMBEDDED_MODE:
        return probe_embedded_schema_version(
            store_locator.embedded_database_dir(hive_dir), timeout=timeout
        )
    return probe_server_schema_version(hive_dir, timeout=timeout)


# ---- a store that was not upgraded (bh-63drij) ------------------------------------------------

#: Where the one-machine upgrade steps are. A full URL: an installed bh has no docs folder.
UPGRADE_GUIDE_URL = (
    "https://github.com/beadhive/beadhive/blob/main/docs/UPGRADING.md"
    "#upgrade-one-store-from-bd-13x-to-14x"
)


def _behind_store_schema(hive_dir) -> int | None:
    """The schema of ``hive_dir``'s store as a newer bd sees it (it states an old schema only in
    its refusal). ``None`` with no store here or when it cannot be read."""
    try:
        hive = Path(hive_dir)
        mode = store_locator.dolt_mode(hive)
        if mode is None:
            return None
        if mode == _EMBEDDED_MODE:
            return probe_raw_schema_version(hive, dolt_mode=mode).version
        return probe_server_schema_version(hive, store_behind=True).version
    except Exception:  # an unprobeable store is "cannot judge"
        return None


def store_upgrade_advice(
    hive_dir, version_line: str | None = None, *, store_schema=_behind_store_schema
) -> str | None:
    """What to do when the local bd cannot use ``hive_dir``'s store until it is upgraded, else
    ``None``. Reads only: bh never upgrades a store.

    Cost: under a tagged bd 1.4.0 or newer, one ``bd sql`` schema read; under any other bd
    nothing is probed. No command calls this on the path of a healthy claim or bead read."""
    if version_line is None:
        version_line = _local_bd_version_string()
    found = bd_version.tagged_release(version_line)
    if found is None or found < bd_version.MIN_BD_FOR_MIGRATED_STORE:
        return None
    schema = store_schema(hive_dir)
    if bd_version.store_fit(found, schema) is not bd_version.StoreFit.STORE_NOT_UPGRADED:
        return None
    shown = ".".join(str(n) for n in found)
    return (
        f"the bead store needs an upgrade: it is at schema v{schema}, and bd {shown} cannot use "
        f"it until it is at v{bd_version.MIGRATED_STORE_SCHEMA}.\n"
        "  The upgrade is one way: bd 1.3.x cannot open the store afterwards.\n"
        f"  Push and back up first. bd {shown} cannot push this store: use bd 1.3.x for that.\n"
        f"  Then run: bd -C {shlex.quote(str(hive_dir))} migrate schema\n"
        "  If bd refuses because the store has a remote and no other machine uses it, "
        "add --force.\n"
        f"  Guide: {UPGRADE_GUIDE_URL}"
    )


# ---- lineage: split-brain detection (bh-s9cdk) -----------------------------------------------
#
# A THIRD failure shape, distinct from the two `_scan_dolt_ref`/`sync_remote` already name
# ("behind" — a normal pull fixes it; "diverged" — ahead AND behind, but still one DAG a merge
# can resolve): two stores whose histories share NO COMMON ANCESTOR at all. Measured directly
# (bh-s9cdk's own repro): `bd`'s embedded engine auto-pushes by default, and a raw bd push
# bypasses bh's managed epoch-fence reservation, so two hosts can each publish an independently-
# `bd init`'d/rebuilt lineage to the same remote and never notice — both read
# healthy, `bd stats`/`bd list` agree, and the two DAGs only collide the day something tries to
# converge them. `bd`'s own messages at that point are actively misleading: a merge reports "row
# conflicts require operator resolution" (implying beads to go reconcile — there are none) and a
# push reports "non-fast-forward ... behind its remote" (implying a pull fixes it — it cannot).
# Neither is true; the real condition needs its own name.
#
# The exact wording `dolt merge-base` prints (on stderr, exit 1) when the two commits share no
# common ancestor — measured directly against a real dolt binary (dolt 2.2.3): two independently
# `dolt init`'d stores force-pushed onto the same remote in turn, then fetched from a third
# clone.
NO_COMMON_ANCESTOR_MARKER = "no common ancestor"

DEFAULT_LINEAGE_PROBE_TIMEOUT = 15.0  # seconds — local dolt subprocess, no network involved

# The three outcomes `probe_embedded_lineage` distinguishes — see its docstring.
LINEAGE_COMMON_ANCESTOR = "common-ancestor"
LINEAGE_SPLIT_BRAIN = "split-brain"
LINEAGE_UNKNOWN = "unknown"

# Named, not left to be reinvented at each call site (doctor's warning text quotes this
# verbatim): what the acceptance bar calls "the recovery path is documented and named" — when
# both sides' content is verified equal (`bd list`/`bd stats` agreeing is NOT that verification;
# it takes an actual id-set diff), the non-canonical host is re-hydrated from the other
# (`bd bootstrap` against the canonical remote), discarding its local lineage. A merge is never
# attempted: there is no common ancestor for one to resolve against.
SPLIT_BRAIN_RECOVERY = (
    "re-hydrate the non-canonical host from the remote (`bd bootstrap`), discarding its local "
    "lineage — do not attempt a merge or pull, there is no common ancestor for either to "
    "resolve against. Verify content equality first (a real id-set diff, not just matching "
    "`bd stats`). See docs/design/multi-host-model-adr.md."
)


@dataclass(frozen=True)
class LineageProbeResult:
    """Outcome of :func:`probe_embedded_lineage`.

    ``status``:
      - ``LINEAGE_COMMON_ANCESTOR`` — local and the named remote-tracking branch share history;
        ordinary ahead/behind divergence, if any, is resolvable by a normal merge/pull.
      - ``LINEAGE_SPLIT_BRAIN``     — ``dolt merge-base`` reports no common ancestor: two
        unrelated DAGs, the exact condition bh-s9cdk exists to name. Unmergeable by
        construction — see :data:`SPLIT_BRAIN_RECOVERY` for the remedy.
      - ``LINEAGE_UNKNOWN``         — could not be determined locally (not a Dolt dir, the
        remote-tracking branch hasn't been fetched onto this host yet, or ``dolt merge-base``
        failed for some other reason). Never coerced into either of the above — see ``detail``.

    ``detail`` explains the value's provenance (success) or why it could not be determined
    (failure) — never blank, mirroring :class:`SchemaProbeResult`."""

    status: str
    detail: str


def probe_embedded_lineage(
    db_dir: Path,
    *,
    local_branch: str = "main",
    remote_branch: str = "remotes/origin/main",
    timeout: float = DEFAULT_LINEAGE_PROBE_TIMEOUT,
) -> LineageProbeResult:
    """Whether ``local_branch`` and ``remote_branch`` share a common ancestor in the embedded
    Dolt store at ``db_dir`` — ``dolt --data-dir <db_dir> merge-base <local> <remote>``, queried
    directly against the on-disk store (the same "bypass bd's embedded-mode refusal" seam
    :func:`probe_embedded_schema_version` already uses).

    READ-ONLY and LOCAL-ONLY by design: this never runs ``dolt fetch``. A caller must already
    have a resolvable ``remote_branch`` on this host — measured: ``dolt push`` updates its own
    remote-tracking ref as a side effect of negotiating the transfer, so any host that has ever
    pushed/pulled against this remote already has one. An unresolvable remote branch is reported
    honestly as :data:`LINEAGE_UNKNOWN` rather than triggering a fetch this probe was never
    asked to pay for — the same discipline ``safety._scan_dolt_ref`` already applies to the
    git-transport shape (bh-ummb9.3)."""
    if not (db_dir / ".dolt").is_dir():
        return LineageProbeResult(
            LINEAGE_UNKNOWN, f"{db_dir} is not a Dolt data directory (no .dolt/)"
        )
    res = run(
        ["dolt", "--data-dir", str(db_dir), "merge-base", local_branch, remote_branch],
        check=False,
        capture=True,
        timeout=timeout,
    )
    combined = f"{res.stdout or ''}\n{res.stderr or ''}".strip()
    if res.returncode == 0 and (res.stdout or "").strip():
        sha = res.stdout.strip().splitlines()[0]
        return LineageProbeResult(LINEAGE_COMMON_ANCESTOR, f"common ancestor {sha[:12]}")
    if NO_COMMON_ANCESTOR_MARKER in combined.lower():
        return LineageProbeResult(
            LINEAGE_SPLIT_BRAIN,
            f"`dolt merge-base {local_branch} {remote_branch}` in {db_dir}: "
            f"{NO_COMMON_ANCESTOR_MARKER}",
        )
    return LineageProbeResult(
        LINEAGE_UNKNOWN,
        combined.splitlines()[-1] if combined else f"dolt merge-base exited {res.returncode}",
    )


# ---- local bd binary's own supported version (LatestVersion()) ------------------------------


def _local_cache_path() -> Path:
    return config.cache_dir() / _LOCAL_VERSION_CACHE_FILENAME


def _read_local_bd_version_string(timeout: float) -> str | None:
    """One `bd --version`. Not called directly — go through :func:`_local_bd_version_string`.

    bd-seam-justified: this host-global probe must not add dolt_health -> bd to the cyclic legacy
    graph; it retains the same explicit timeout at the lower process boundary.
    """
    res = run(["bd", "--version"], check=False, capture=True, timeout=timeout)
    if res.returncode != 0:
        return None
    out = (res.stdout or res.stderr or "").strip()
    return out or None


# SHAPE H (`fleet.once`, bh-w49zv): the local bd binary's version is a HOST-GLOBAL fact — it
# takes no hive, resolves no cwd, and cannot differ between iterations of anything.
#
# THIS WAS `@cache` AND THAT WAS DEFEATED (bh-gy7bc). bh-i6e5g added the memo against a
# SEQUENTIAL loop and measured 12 spawns -> 1. bh-ti7ws then made that loop concurrent, and
# `functools.cache` has no stampede protection: all 15 pool workers missed and all 15 forked
# `bd`, while this docstring went on claiming "the second answer is the first one". Measured
# warm AND cold on the reference host: 15 invocations at 233-255 ms.
#
# `fleet.once` holds a lock across the miss, so N concurrent callers produce ONE `bd --version`.
#
# WHY A MEMO HERE RATHER THAN THE HOIST shape H prefers: the value is consumed three call levels
# below the pool boundary (`fanout` -> `_probe` -> `hive_schema.refresh_with_detail` ->
# `local_bd_schema_version`), and threading it down would change two public signatures for an
# identical observable result. The hoist is still the right default — see `fleet.py`'s shape H.
_local_bd_version_string = fleet.once(
    lambda: _read_local_bd_version_string(DEFAULT_SCHEMA_PROBE_TIMEOUT)
)


def _read_local_cache() -> dict:
    try:
        data = json.loads(_local_cache_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_local_cache(data: dict) -> None:
    path = _local_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


# ---- scratch-probe isolation (bh-nzprm1) ------------------------------------------------------
#
# The scratch `bd init` below used to inherit the caller's whole environment and HOME. On a host
# whose bd is configured for the shared dolt server — `BEADS_DOLT_SHARED_SERVER` /
# `BEADS_DOLT_SERVER_HOST` / `_PORT` / `_SOCKET` in the environment, or a global bd config under
# `~` — that "throwaway" init went to the SERVER: it hung 30 s on xeno-mac (bd 1.4.0) and broke
# every `bh hive ready`, and at worst would have created a `schemaprobe<hex>` database there.
# The probe now runs bd in a constructed environment: an ALLOWLIST of harmless names copied from
# the caller, HOME and every XDG dir pointed inside the scratch directory (so no global bd, dolt
# or git config applies), and no server flag on the argv. bd 1.3.x/1.4.x has no `--embedded`
# flag; embedded is what `bd init` does when neither a flag, an env var nor a config selects a
# server, so taking all three away IS forcing embedded mode.

#: The only caller environment names the scratch probe's children see (`LC_*` is added by
#: prefix). Anything else — every `BEADS_*` server/credential name, `BD_*`, `DOLT_*`, `GIT_*` —
#: is dropped by construction rather than by a denylist that has to know every bd release's
#: names.
SCRATCH_ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "TZ", "USER", "LOGNAME")

#: Name prefixes that select or configure a bd server, bd itself or dolt's global config. The
#: allowlist already excludes them; `_assert_scratch_isolated` re-checks the built env so a
#: future allowlist edit cannot let one through.
SERVER_ENV_PREFIXES = ("BEADS_", "BD_", "DOLT_")

#: `bd init` flags that select a server, the shared server, a remote or another database. The
#: scratch argv carries none of them; `_assert_scratch_isolated` refuses one if it ever appears.
SERVER_INIT_FLAGS = (
    "--server",
    "--shared-server",
    "--external",
    "--global",
    "--database",
    "--db",
    "--remote",
    "--team-server",
    "--recreate-missing",
)

#: Scratch layout: (env name, path under the scratch root). HOME and the XDG dirs are what keep
#: a global bd config (`~/.beads/...`, `$XDG_CONFIG_HOME/bd/...`) and the operator's git/dolt
#: config out of the probe.
_SCRATCH_DIRS = (
    ("HOME", "home"),
    ("XDG_CONFIG_HOME", "home/.config"),
    ("XDG_DATA_HOME", "home/.local/share"),
    ("XDG_STATE_HOME", "home/.local/state"),
    ("XDG_CACHE_HOME", "home/.cache"),
    ("XDG_RUNTIME_DIR", "run"),
    ("TMPDIR", "tmp"),
)
_SCRATCH_WORK = "work"  # the `bd init` cwd; its `.beads/` is the throwaway store

REASON_PROBE_FAILED = "bd_schema_probe_failed"
REASON_PROBE_TIMEOUT = "bd_schema_probe_timeout"
REASON_FALLBACK = "bd_schema_fallback"
PROBE_FAILURE_REASONS = (REASON_PROBE_FAILED, REASON_PROBE_TIMEOUT)

#: Opt-in (default off): when the scratch probe fails, answer from `KNOWN_BD_SCHEMA_VERSIONS`
#: instead of "unknown". Truthy values: 1 / true / yes / on.
ENV_SCHEMA_FALLBACK = "BH_BD_SCHEMA_FALLBACK"

#: Measured `LatestVersion()` per bd release line (1.3.0 and 1.3.4 -> 66, 1.4.0 and 1.4.2 -> 74).
#: Used ONLY as a labelled fallback when the probe fails and
#: `BH_BD_SCHEMA_FALLBACK` is on — never cached as measured. Pattern is matched against the
#: `bd --version` string.
KNOWN_BD_SCHEMA_VERSIONS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\bversion 1\.3\.\d+\b"), 66),
    (re.compile(r"\bversion 1\.4\.[02]\b"), 74),
)


def scratch_probe_env(scratch: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The exact environment the scratch probe's ``bd`` and ``dolt`` run with, creating the
    scratch HOME/XDG/TMPDIR directories it names. *base* (default ``os.environ``) contributes
    only `SCRATCH_ENV_ALLOWLIST` names and ``LC_*``."""
    base = os.environ if base is None else base
    env = {name: base[name] for name in SCRATCH_ENV_ALLOWLIST if base.get(name)}
    env.update({k: v for k, v in base.items() if k.startswith("LC_") and v})
    for name, rel in _SCRATCH_DIRS:
        path = scratch / rel
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        env[name] = str(path)
    # git: no system config, and no discovery of a repository enclosing the scratch dir.
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CEILING_DIRECTORIES"] = str(scratch)
    return {k: v for k, v in env.items() if not k.startswith(SERVER_ENV_PREFIXES)}


def scratch_init_args(prefix: str) -> list[str]:
    """The scratch probe's one `bd init` arguments (after ``bd``) — embedded by omission of
    every server flag."""
    return ["init", "--prefix", prefix, "--non-interactive"]


class ScratchIsolationError(RuntimeError):
    """The scratch probe was about to run bd with something that could reach a server."""


def _assert_scratch_isolated(args: list[str], env: Mapping[str, str], scratch: Path) -> None:
    """Refuse to spawn unless *args* carries no server flag, *env* no server-selecting name,
    and HOME/XDG/TMPDIR all point inside *scratch*. The last line of the server-safety
    guarantee: every code path of the probe goes through here before bd runs."""
    for arg in args:
        flag = arg.split("=", 1)[0]
        if (
            flag in SERVER_INIT_FLAGS
            or flag.startswith("--server-")
            or flag.startswith("--proxied-server")
        ):
            raise ScratchIsolationError(f"server flag {flag!r} on the scratch bd argv")
    leaked = sorted(k for k in env if k.startswith(SERVER_ENV_PREFIXES))
    if leaked:
        raise ScratchIsolationError(f"server env names in the scratch env: {', '.join(leaked)}")
    root = scratch.resolve()
    for name, _rel in _SCRATCH_DIRS:
        value = env.get(name)
        if not value or not Path(value).resolve().is_relative_to(root):
            raise ScratchIsolationError(f"{name} is not inside the scratch directory")


def _scratch_probe_local_version(timeout: float) -> SchemaProbeResult:
    """Learn the LOCAL bd binary's own `LatestVersion()` empirically: no CLI surface reports it
    directly in the non-error path (module docstring, finding 3's own gap applies here too), so
    this inits a THROWAWAY store in an OS temp directory — never a registered hive, never
    `~/.beadhive` — and reads its freshly-created schema version, which is `LatestVersion()` by
    construction (a fresh `bd init` runs every migration the binary knows). Cached by the caller
    so this only runs once per bd binary, not once per check (`local_bd_schema_version`).

    ISOLATED (bh-nzprm1, see the section comment above): bd and dolt run with
    `scratch_probe_env` — no `BEADS_*`/`BD_*`/`DOLT_*` name, HOME and XDG inside the scratch
    dir — and `scratch_init_args`, which carries no server flag; `_assert_scratch_isolated`
    checks both before anything spawns. A scratch store whose metadata nonetheless says
    `dolt_mode: "server"` is reported as a failure, never queried.

    BOUNDED: one wall-clock budget of *timeout* seconds covers `bd init` and the `dolt` read.
    `bd init` runs under `run.bounded` (own process group, reaped on expiry), so a wedged bd —
    or anything it started — cannot outlive the bound. Every failure, the timeout included,
    comes back as a `SchemaProbeResult` with ``version=None``, a ``probe failed: ...`` detail
    and a `PROBE_FAILURE_REASONS` reason code; nothing raises into the readiness check.

    bh-j68p3 MEASURED this cold, at 20 registered hives on beadhive-factory: `bd init` here
    costs ~4.7-4.9s regardless of `--skip-agents --skip-hooks --quiet` (three separate 3-run
    samples, load average ~1.5-4.3/24 cores) — AGENTS.md/git-hooks/Cursor scaffolding and
    output formatting are NOT the cost, so this probe passes no scaffolding-skip flags: some
    `bd` builds reject an unknown flag outright (`Error: unknown flag: --skip-bogus`), which
    would silently blackout this entire probe (`_bd_schema_skew_warnings`'s `local.version is
    None` short-circuit) in exchange for a few filesystem writes in a THROWAWAY directory that
    gets rm -rf'd immediately after — zero measured upside for a real compatibility risk. The
    ~4.8s itself is dolt applying every migration the binary knows (`dolt init` alone measures
    ~90ms; the gap is bd's migration replay, not process start-up) — the real cost
    `LatestVersion()` has no cheaper way to observe (no `bd` subcommand reports it without
    materializing a store; `bd version --json`'s `schema_version` and `bd migrate
    --inspect`'s are the module docstring's two decoys). The EXISTING cache already keys on
    `bd --version`'s exact string (`local_bd_schema_version`), so this runs once per bd
    binary, not once per cache-clear.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="bh-wnly-schema-probe-") as tmp:
            return _scratch_probe_in(Path(tmp), timeout)
    except ScratchIsolationError as exc:
        return SchemaProbeResult(None, f"probe failed: refused — {exc}", None, REASON_PROBE_FAILED)
    except OSError as exc:
        return SchemaProbeResult(None, f"probe failed: {exc}", None, REASON_PROBE_FAILED)


def _scratch_probe_in(scratch: Path, timeout: float) -> SchemaProbeResult:
    """`_scratch_probe_local_version`'s body, inside an existing scratch directory.

    bd-seam-justified: this scratch-only probe must not add dolt_health -> bd to the cyclic
    legacy graph, and it needs an exact scrubbed environment plus a process-group bound that the
    bd seam does not offer; cwd and timeout remain explicit at the lower process boundary.
    """
    deadline = time.monotonic() + timeout
    env = scratch_probe_env(scratch)
    work = scratch / _SCRATCH_WORK
    work.mkdir()
    prefix = f"schemaprobe{uuid.uuid4().hex[:8]}"
    args = scratch_init_args(prefix)
    _assert_scratch_isolated(args, env, scratch)
    try:
        init = bounded(
            ["bd", *args],
            timeout=timeout,
            label="bd schema probe (scratch `bd init`)",
            capture=True,
            env=env,
            cwd=str(work),
            exact_env=True,
        )
    except ChildTimeout:
        return SchemaProbeResult(
            None,
            f"probe failed: scratch `bd init` did not finish within {timeout:g}s and was "
            "terminated",
            None,
            REASON_PROBE_TIMEOUT,
        )
    if init.returncode != 0:
        failed = _probe_failure(init, tool="bd init", target="the scratch directory")
        return SchemaProbeResult(None, f"probe failed: {failed.detail}", None, REASON_PROBE_FAILED)
    if store_locator.dolt_mode(work) == "server":
        return SchemaProbeResult(
            None,
            'probe failed: the scratch `bd init` recorded dolt_mode="server"; not queried',
            None,
            REASON_PROBE_FAILED,
        )
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return SchemaProbeResult(
            None,
            f"probe failed: the {timeout:g}s budget was spent by `bd init`",
            None,
            REASON_PROBE_TIMEOUT,
        )
    try:
        probed = probe_embedded_schema_version(
            store_locator.embedded_database_dir(work, database=prefix),
            timeout=remaining,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return SchemaProbeResult(
            None,
            f"probe failed: reading the scratch store did not finish within {timeout:g}s",
            None,
            REASON_PROBE_TIMEOUT,
        )
    if probed.version is None:
        return SchemaProbeResult(None, f"probe failed: {probed.detail}", None, REASON_PROBE_FAILED)
    return SchemaProbeResult(probed.version, "measured via a throwaway scratch `bd init`")


def _fallback_enabled() -> bool:
    return os.environ.get(ENV_SCHEMA_FALLBACK, "").strip().lower() in {"1", "true", "yes", "on"}


def known_bd_schema_version(version_string: str) -> int | None:
    """The measured `LatestVersion()` for a known bd release, from `KNOWN_BD_SCHEMA_VERSIONS`."""
    for pattern, version in KNOWN_BD_SCHEMA_VERSIONS:
        if pattern.search(version_string):
            return version
    return None


def local_bd_schema_version(*, timeout: float = SCRATCH_INIT_TIMEOUT) -> SchemaProbeResult:
    """The LOCAL bd binary's own supported schema version — the other half of the comparison
    `schema_skew_advisory` needs. Cached under `config.cache_dir()`, keyed by `bd --version`'s
    exact output, so the (relatively expensive — a real `bd init`) scratch probe only runs once
    per bd binary rather than once per invocation; a `brew upgrade beads` changes the version
    string and naturally invalidates the cache.

    Only a MEASURED value is cached. When the probe fails, the result carries a
    `PROBE_FAILURE_REASONS` reason code — or, with `BH_BD_SCHEMA_FALLBACK` on and a known bd
    release, the `KNOWN_BD_SCHEMA_VERSIONS` value with reason code `REASON_FALLBACK` and a
    ``fallback:`` detail. Neither is written to the cache, so the next run probes again."""
    # No `timeout=` argument: shape H, one host-global question with one bound. Passing the
    # caller's timeout through was a SECOND bug in the old `@cache` version — it keyed the memo
    # on the bound, so the 15 s caller (`hive_schema`) and the 30 s caller (here) each got their
    # own entry and `bd --version` ran at least twice even without a pool. `bd --version`
    # measures at ~233 ms; the tighter bound is the right one for both.
    version_string = _local_bd_version_string()
    if version_string is None:
        return SchemaProbeResult(None, "bd is not available (`bd --version` failed)")
    cache = _read_local_cache()
    cached = cache.get(version_string)
    if isinstance(cached, dict) and isinstance(cached.get("version"), int):
        return SchemaProbeResult(cached["version"], f"cached: {cached.get('detail', '')}".strip())

    probed = _scratch_probe_local_version(timeout)
    if probed.version is not None:
        cache[version_string] = {"version": probed.version, "detail": probed.detail}
        _write_local_cache(cache)
        return probed
    known = known_bd_schema_version(version_string) if _fallback_enabled() else None
    if known is None:
        return probed
    return dataclasses.replace(
        probed,
        version=known,
        detail=(
            f"fallback: known-version table for {version_string} (not measured; {probed.detail})"
        ),
        reason_code=REASON_FALLBACK,
    )


# ---- who is actually running (bh-hqmcl) ------------------------------------------------------
#
# THE ENDPOINT PROBE ABOVE CANNOT SEE A ZOMBIE, and that is this section's whole reason to exist.
# `probe_endpoint` asks "does something answer the MySQL handshake on this port", which is the
# right question for "is the engine DOWN" and the wrong one for "is the engine SOUND": an orphan
# on beadhive-factory kept LISTENing on 127.0.0.1:3308 while its datadir was unlinked underneath
# it, survived a deliberate host wipe/reinstall, and answered every probe. A zombie reads as
# healthy — this epic's theme in one process.
#
# THREE THINGS DISAGREED ON THAT HOST, and bh could not state which to believe:
#   * `bh config show` said `dolt.backend: docker`, provenance host
#   * the filesystem had no `~/.beads/shared-server` at all
#   * the running process was a native nix dolt-2.2.3 shared-server on a deleted datadir
# `reconcile` answers that: it names all three and says which is AUTHORITATIVE.
#
# AND THE COUNT HAD NO STATED ANSWER EITHER. Eight `dolt sql-server` processes were found here
# during the 2026-08-08 maintenance window — one shared, four per-CACHED-hive, two orphaned test
# servers on deleted pytest tmpdirs — and nothing in bh said how many there SHOULD be, so nobody
# could tell the leaks from the fleet. The inventory below is per-process for that reason: an
# aggregate "the server is up" cannot express "…and five others are up that nobody asked for".
#
# READ-ONLY, like the rest of this module. Nothing here kills, restarts or adopts anything: the
# 2026-08-08 window had to be executed by hand precisely because `bd dolt stop` refuses a server
# bd calls "external", and inventing a killer for the server every migrated hive depends on is
# not a patch-sized change. Reporting it is.

#: A datadir that no longer exists shows up in `/proc/<pid>/cwd` with this suffix — the kernel's
#: own marker for an unlinked directory a process still holds open. The cheapest possible zombie
#: detector, and it needs no cooperation from dolt or bd.
_DELETED_SUFFIX = " (deleted)"


@dataclass(frozen=True)
class RunningServer:
    """One live ``dolt sql-server`` process on this host, and what it is actually serving."""

    pid: int

    datadir: str
    """The directory the process holds as its cwd — where dolt is serving from."""

    datadir_exists: bool
    """False for a ZOMBIE: the datadir was unlinked while the server kept running and kept
    answering. This is the state that reads as healthy through an endpoint probe."""

    config_path: str
    """The ``--config`` file from the process's argv, or "". This is what an operator otherwise
    has to reconstruct from ``/proc/<pid>/cmdline`` to restart a server by hand — which is
    exactly what the 2026-08-08 maintenance window had to do."""

    role: str
    """What this server IS in bh's terms: ``shared`` (bd's one-per-host server, which bd itself
    calls "external" and refuses to stop), ``cache`` (one per hydrated cache hive — a category
    nothing in bh previously named), or ``unknown`` (a scratch/test server, the shape both
    orphans found on 2026-08-08 had)."""

    def as_dict(self) -> dict:
        return {
            "pid": self.pid,
            "datadir": self.datadir,
            "datadir_exists": self.datadir_exists,
            "config_path": self.config_path,
            "role": self.role,
        }


def _proc_cwd(pid: int) -> tuple[str, bool]:
    """``(path, exists)`` for a pid's cwd, read from procfs.

    ``("", True)`` when procfs is unavailable (macOS, a vanished process) — an unknown datadir is
    UNKNOWN, never missing. Guessing "deleted" from an absent ``/proc`` would manufacture a
    zombie on every non-Linux host, which is the manufactured-finding class bh-7m2h9 named.
    """
    try:
        target = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return "", True
    if target.endswith(_DELETED_SUFFIX):
        return target[: -len(_DELETED_SUFFIX)], False
    return target, Path(target).exists()


def _server_role(datadir: str) -> str:
    """Classify one running server by where it serves from — see :attr:`RunningServer.role`."""
    if not datadir:
        return "unknown"
    path = Path(datadir)
    roots = ((store_locator.shared_server_dir(), "shared"), (config.cache_dir(), "cache"))
    for root, role in roots:
        try:
            path.relative_to(root)
        except (OSError, ValueError):
            continue
        return role
    return "unknown"


def _is_dolt_server(argv: list[str]) -> bool:
    """True iff this ``ps`` row is a real ``dolt sql-server``, not something that mentions one.

    The dolt token must be at argv position 0 (an ordinary binary — what this host runs:
    ``/nix/store/…/bin/dolt sql-server``) or position 1 (an interpreter plus a wrapper script,
    which is how a shell-wrapped dolt renders: ``/bin/sh /…/bin/dolt sql-server``), and it must be
    immediately followed by ``sql-server``.

    THE POSITION BOUND IS THE POINT, not decoration. Every `ps` row of a shell running a probe
    for these servers contains the words — ``grep --color=auto dolt sql-server`` has the dolt
    token at index 2 — and a matcher that counts those manufactures servers that do not exist.
    That is the same manufactured-finding class this epic is about, pointed at itself.
    """
    for index in (0, 1):
        if len(argv) > index + 1 and Path(argv[index]).name == "dolt":
            return argv[index + 1] == "sql-server"
    return False


def running_servers(*, timeout: float = 10.0) -> list[RunningServer]:
    """Every live ``dolt sql-server`` on this host, with the datadir each one serves.

    From ``ps``, not from ``bd dolt status``, and deliberately so — for the same reason
    :func:`probe_endpoint` avoids a bd-reported PID: bd reported ``"pid": 0, "running": false``
    for a LIVE external server answering real queries (bh-u562.1 finding 9), and it cannot see a
    server it does not own at all, which is every server this function exists to find.

    Best-effort: an unavailable or unparseable ``ps`` yields ``[]`` rather than raising. A
    diagnostic that can fail the verb it diagnoses is a diagnostic that gets removed.

    Reads through :func:`beadhive.run.ps_argv`, which owns the ``-eww`` + headerless flags and
    the reason for them. Measured here at ``COLUMNS=80``: without ``-ww`` the real invocation
    ``/nix/store/…-dolt-2.2.3/bin/dolt sql-server --config …`` loses the ``sql-server`` token
    entirely, so this function found ZERO servers and `bh doctor` reported "dolt servers on this
    host: 0" — a silent all-clear, on an interactive terminal, from the detector written to stop
    exactly that.
    """
    res = run(ps_argv("pid=,args="), check=False, capture=True, timeout=timeout)
    if res.returncode != 0:
        return []
    servers: list[RunningServer] = []
    for line in (res.stdout or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        pid_text, args = parts
        argv = args.split()
        if not _is_dolt_server(argv):
            continue
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        config_path = ""
        if "--config" in argv:
            index = argv.index("--config")
            if index + 1 < len(argv):
                config_path = argv[index + 1]
        datadir, exists = _proc_cwd(pid)
        servers.append(
            RunningServer(
                pid=pid,
                datadir=datadir,
                datadir_exists=exists,
                config_path=config_path,
                role=_server_role(datadir),
            )
        )
    return servers


def zombies(servers: list[RunningServer] | None = None) -> list[RunningServer]:
    """The running servers whose datadir no longer exists — the ones that read as healthy.

    Named separately from :func:`running_servers` because this is the list callers gate on, and
    because "how many servers are running" is a fact while "how many of them are lying to you"
    is a finding.
    """
    return [s for s in (running_servers() if servers is None else servers) if not s.datadir_exists]


@dataclass(frozen=True)
class Reconciliation:
    """The three-way answer bh-hqmcl asked for: config vs filesystem vs the running process."""

    backend: str
    """``dolt.backend`` as CONFIG declares it."""

    shared_server_dir: str
    """bd's shared-server root."""

    shared_server_dir_exists: bool

    servers: list[RunningServer]

    authoritative: str
    """WHICH of the three bh believes — stated, rather than left to the reader."""

    detail: str
    """Why, including the disagreement when there is one."""


#: The authority order, and it is not arbitrary. THE RUNNING PROCESS WINS, because it is the only
#: one of the three that can be serving queries right now: on beadhive-factory `bh config show`
#: said `docker` and the filesystem said "no shared-server directory", while a native nix
#: dolt-2.2.3 was answering on 3308 with its datadir unlinked. Config states an INTENTION, the
#: filesystem states what was LAID DOWN, and only the process states what is HAPPENING. A reader
#: who trusts either of the first two acts on a server that is not the one answering.
_AUTHORITY = "the running process"


def reconcile() -> Reconciliation:
    """Reconcile ``dolt.backend``, the shared-server directory, and the running process(es).

    States which is authoritative (:data:`_AUTHORITY`) instead of printing three facts and
    leaving the operator to choose — which is what the host that produced this bead did, for
    three days, while a zombie answered every probe.
    """
    try:
        cfg = config.load()
    except Exception:  # noqa: BLE001 — a diagnostic must survive an unloadable config
        cfg = {}
    backend = str((cfg.get("dolt") or {}).get("backend") or "") or "(unset)"
    shared_dir = store_locator.shared_server_dir()
    servers = running_servers()
    dead = [s for s in servers if not s.datadir_exists]
    shared = [s for s in servers if s.role == "shared"]

    if dead:
        detail = (
            f"{len(dead)} running dolt sql-server(s) serve a datadir that NO LONGER EXISTS "
            f"(pid(s) {', '.join(str(s.pid) for s in dead)}). They still accept connections, so "
            "an endpoint probe reports them healthy. Believe the process list, not the probe."
        )
    elif not servers:
        detail = (
            f"no dolt sql-server is running on this host; config declares dolt.backend={backend} "
            f"and the shared-server dir "
            f"{'exists' if shared_dir.exists() else 'does NOT exist'}. Nothing is serving, so "
            "config states an intention that is not in force."
        )
    elif not shared and backend not in ("", "(unset)"):
        detail = (
            f"{len(servers)} dolt sql-server(s) are running but NONE serves bd's shared-server "
            f"dir ({shared_dir}); config declares dolt.backend={backend}. What is running does "
            "not match what config describes."
        )
    else:
        detail = (
            f"{len(servers)} dolt sql-server(s) running "
            f"({len(shared)} shared, {sum(1 for s in servers if s.role == 'cache')} per-cache, "
            f"{sum(1 for s in servers if s.role == 'unknown')} unattributed); "
            f"config declares dolt.backend={backend}."
        )
    return Reconciliation(
        backend=backend,
        shared_server_dir=str(shared_dir),
        shared_server_dir_exists=shared_dir.exists(),
        servers=servers,
        authoritative=_AUTHORITY,
        detail=detail,
    )


# ---- the advisory (bh-gnqc's shape + tone) ---------------------------------------------------


def schema_skew_advisory(
    hive_label: str,
    local: SchemaProbeResult,
    recorded_version: int | None,
) -> str | None:
    """A one-paragraph, bh-gnqc-toned warning when the LOCAL bd's supported version is BELOW a
    hive's recorded schema version — else ``None``. Advisory, never blocking (this bead's own
    scope boundary): it does not migrate, pin, or refuse anything, only names both numbers and
    the likely cause so the operator can decide.

    Silent (returns ``None``) whenever either side is unknown — an unconfirmed local version or
    an absent recorded value is "nothing to compare", not "confirmed safe"; callers that need to
    distinguish "no skew" from "couldn't check" read `local`/`recorded_version` themselves (see
    `hive_schema`'s staleness helpers for the HQ-recorded side of that distinction — AC4's
    "never a false all-clear" is enforced by the CALLER not treating a silent return here as a
    green light, not by this function guessing)."""
    if local.version is None or recorded_version is None:
        return None
    if local.version >= recorded_version:
        return None
    return (
        f"⚠ hive '{hive_label}': recorded schema version v{recorded_version} is AHEAD of this "
        f"host's bd (supports up to v{local.version}, {recorded_version - local.version} "
        f"migration(s) behind) — opening this hive's store with this bd will likely fail with "
        f'"schema version mismatch". Likely cause: a HEAD/newer bd wrote to this hive on '
        f"another host. Escapes: upgrade this host's bd, or run it against a store that hasn't "
        f"advanced past what this bd supports. Detection only — nothing was migrated, pinned, "
        f"or blocked."
    )


# ---- shape A: every server-mode hive's schema version in ONE query (bh-0gvs3) ---------------
# CLASSIFICATION, per fleet.py's rule — do this before writing SQL, not after:
#   `schema_migrations` is a STORED TABLE in each hive's own database, and the per-hive probe
#   (`probe_server_schema_version`) ALREADY reads it with `bd sql`. There is no bd-side
#   derivation layered on top — `MAX(version)` is the value, whether asked once per hive or
#   once for all of them. So shape A applies with no reimplementation risk at all: this is the
#   same query, asked from one connection instead of N.
# NOT COVERED, deliberately: embedded-mode hives. They have no database on the shared server to
# qualify, and bd refuses `bd sql` for them outright (module docstring finding 3). They stay on
# `probe_embedded_schema_version` under shape B — which is why this returns a PARTIAL map and
# the caller must fall back per hive, never treat a missing key as "unknown version".


def bulk_schema_versions(
    targets: list[tuple[Path, str]], *, timeout: float = DEFAULT_SCHEMA_PROBE_TIMEOUT
) -> dict[Path, SchemaProbeResult]:
    """One cross-database query for every ``(hive_dir, database)`` in *targets*.

    Returns a map for the hives that answered. A hive missing from the map is UNANSWERED, not
    "unknown" — the caller falls back to the per-hive probe for it. An outright query failure
    returns ``{}`` so the whole pass falls back, which is the safe direction: a slow correct
    read beats a fast empty one.

    Only server-mode hives with a resolvable database name belong in *targets*; see the
    classification note above.
    """
    if not targets:
        return {}
    # A qualified name is an identifier, not a bind parameter — `bd sql -q` takes one string.
    # Database names come from `.beads/metadata.json`, not user input, and are constrained to
    # the identifier charset by `store_locator.sanitize_database_name`; anything outside it is
    # dropped rather than quoted, so nothing unvetted reaches the query text.
    safe = [(d, db) for d, db in targets if db and db == store_locator.sanitize_database_name(db)]
    if not safe:
        return {}
    query = " UNION ALL ".join(
        f"SELECT '{db}' AS db, MAX(version) AS max_version FROM {db}.schema_migrations"
        for _dir, db in safe
    )
    rows = fleet.sql_rows(fleet.sql(safe[0][0], query, timeout=timeout))
    if not isinstance(rows, list):
        return {}
    by_db = {
        str(r["db"]): r.get("max_version")
        for r in rows
        if isinstance(r, dict) and "db" in r and isinstance(r.get("max_version"), int)
    }
    return {
        hive_dir: SchemaProbeResult(
            by_db[db], f"read via ONE cross-database `bd sql` over {len(safe)} hives ({db})"
        )
        for hive_dir, db in safe
        if db in by_db
    }


# ---- shape A: every server-mode hive's issue_prefix in ONE query (bh-a8sox) ------------------
# CLASSIFICATION, per fleet.py's rule — read bd's own implementation before writing SQL:
#   `bd config get issue_prefix` (cmd/bd/config.go) is not a YAML-only key and not one of the
#   command's special-cased derived values (`backup.enabled`, `beads.role`) — it falls through
#   to `store.GetConfig`, which for the sql-server-backed store
#   (internal/storage/dolt/config.go -> internal/storage/issueops/config_metadata.go) runs
#   `SELECT value FROM config WHERE key = ?` inside a transaction. That is the WHOLE
#   implementation: no resolution layered on top, no merge of a project/global/local tier — the
#   "config resolution is layered" reasoning bh-0gvs3 applied to config reads AS A CLASS does
#   not hold for this specific key. `issue_prefix` is a stored row in the per-database `config`
#   table, same as `schema_migrations`'s version above. Shape A applies.
#
# hub_bulk.DENY_TABLES lists `config` as NEVER-COPY, which is a different claim than NEVER-READ:
# that list governs `INSERT ... SELECT` moving one database's rows INTO another database's
# table (identity corruption — hive A's `issue_prefix` row overwriting hive B's). This function
# does the opposite of a copy: it reads each database's OWN `config` row, labelled by that
# database's own qualified name, and returns them keyed by hive — nothing crosses a database
# boundary except the read-only connection itself, exactly as `bulk_schema_versions` already
# does for `schema_migrations`.
#
# NOT COVERED, deliberately: embedded-mode hives, same as `bulk_schema_versions` — no database
# on the shared server to qualify, so they stay on the per-hive `bd config get` under shape B.


def bulk_issue_prefixes(
    targets: list[tuple[Path, str]], *, timeout: float = DEFAULT_SCHEMA_PROBE_TIMEOUT
) -> dict[Path, str]:
    """One cross-database query for every ``(hive_dir, database)`` in *targets*'s raw
    ``issue_prefix`` value — exactly what the stored row holds (bd's own ``SetConfig`` already
    strips a trailing hyphen at WRITE time, so this needs no normalization to match what
    ``bd config get issue_prefix`` prints; any further normalization, e.g.
    ``hive_repair.normalize_prefix``, is left to the caller, same as the per-hive path already
    does).

    Returns a map for the hives that answered; a hive missing from the map is UNANSWERED (no
    row, a dropped unsafe database name, or a query failure) — the caller falls back to the
    per-hive ``bd config get`` for it, never treats a missing key as "no prefix configured"."""
    if not targets:
        return {}
    safe = [(d, db) for d, db in targets if db and db == store_locator.sanitize_database_name(db)]
    if not safe:
        return {}
    query = " UNION ALL ".join(
        f"SELECT '{db}' AS db, value FROM {db}.config WHERE `key` = 'issue_prefix'"
        for _dir, db in safe
    )
    rows = fleet.sql_rows(fleet.sql(safe[0][0], query, timeout=timeout))
    if not isinstance(rows, list):
        return {}
    by_db = {
        str(r["db"]): str(r["value"])
        for r in rows
        if isinstance(r, dict) and "db" in r and isinstance(r.get("value"), str)
    }
    return {hive_dir: by_db[db] for hive_dir, db in safe if db in by_db}
