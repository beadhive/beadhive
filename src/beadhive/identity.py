"""Resolve the clone root and derive repo identities from git-workspace paths.

``workspace_root`` is the single choke point for clone location. Resolution order is an
explicit ``$GIT_WORKSPACE``, then ``git_workspace.mode``/``root`` configuration, then the
bh-owned ``<BH_HOME>/ws`` default. A populated legacy ``~/workspace`` is retained when no
explicit choice exists so an upgrade never silently relocates existing clones.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from pathlib import Path

from .config_binding import FacadeBinding
from .run import run

_config = FacadeBinding(f"{__package__}.config")

#: An already-loaded effective config that ``workspace_root`` resolves from instead of calling
#: ``config.load()`` again. Unset (the default) means "load fresh", exactly as before.
_scoped_config: ContextVar[Mapping | None] = ContextVar("workspace_root_config", default=None)


@contextmanager
def config_scope(cfg: Mapping | None) -> Iterator[None]:
    """Resolve ``workspace_root`` from ``cfg`` for this (thread/task-local) scope.

    ``workspace_root`` sits under every ``run.run`` child-env fill and every
    ``registry.hive_dir``, so one validation lane used to call ``config.load()`` ~64 times —
    each a full committed-SQL read + parse when SQL config is selected (bh-931we). A caller
    that already holds the cfg for the whole operation (a validation lane, a selective run)
    threads it here instead. This is the same contract as passing ``cfg=`` down explicitly:
    the scope ends with the operation, and the next operation loads (and requalifies) anew.
    ``None`` leaves resolution unchanged; an explicit ``$GIT_WORKSPACE`` still wins.
    """
    if cfg is None:
        yield
        return
    token = _scoped_config.set(cfg)
    try:
        yield
    finally:
        _scoped_config.reset(token)


#: How long a process-memoized effective config may be served before it is re-resolved. This is
#: the backstop that keeps a process that lives longer than a single verb (a polling loop, a
#: serving verb that slipped past the explicit exclusion in ``cli._root``) from serving a stale
#: ``git_workspace`` forever: a committed-SQL fleet snapshot has no cheap identity (reading its
#: head IS the expensive call), so its staleness is bounded by time rather than keyed.
PROCESS_CONFIG_TTL_SECONDS = 30.0

#: Injectable monotonic clock so the TTL is tested with a fake, never with sleeps.
_clock: Callable[[], float] = time.monotonic


class _ProcessConfigMemo:
    """One effective config per (config-source identity, TTL window) — OPT-IN per process.

    Why it exists (bh-olnhf): every child ``bh`` spawns goes ``run.child_env`` ->
    ``workspace_root`` -> ``config.load()``, and on a SQL-HQ host each load re-qualifies the
    committed fleet snapshot and parses ~66 YAML documents (0.3-1 s). A ``bh`` verb that shells
    out to ``bd`` N times paid that N times for one unchanging ``GIT_WORKSPACE``.

    Only the loaded *config* is memoized, never the derived root: ``$GIT_WORKSPACE`` is still
    read live on every call and the legacy-workspace guard still inspects the filesystem, so
    env > config > internal-default precedence is evaluated exactly as before.

    Long-lived processes (``bh-host-daemon``, ``bh-mcp``, ``beadhive-frame-bridge``) never
    enable it — they do not pass through ``cli.main`` — so they stay on the uncached path. The
    two long-lived verbs that DO go through the CLI (``bh host``, ``bh mcp``) are excluded in
    ``cli._root``. Anything else that loops is bounded by the memo's own invalidation:

    * the host config file and git fleet file signatures (ino/size/mtime) are part of the key,
      so an edit — in this process or another — is seen on the next call;
    * an in-process write (``config.save`` replaces the host file atomically) changes that same
      signature, so this process's own host-config edits are seen on the next call too;
    * entries expire after :data:`PROCESS_CONFIG_TTL_SECONDS`, which is the only thing that
      bounds a change to the SQL-backed fleet snapshot made by ANOTHER process.

    Only successful loads are stored: ``FileNotFoundError`` and every other failure re-raises
    and is retried by the next call, exactly as the uncached path behaves.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._depth = 0
        self._entry: tuple[tuple, float, Mapping] | None = None

    @property
    def enabled(self) -> bool:
        return self._depth > 0

    def enter(self) -> None:
        with self._lock:
            self._depth += 1

    def exit(self) -> None:
        with self._lock:
            self._depth -= 1
            if self._depth <= 0:
                self._depth = 0
                self._entry = None

    @staticmethod
    def _signature(path: Path) -> tuple:
        try:
            st = path.stat()
        except OSError:
            return (str(path), None)
        return (str(path), st.st_ino, st.st_size, st.st_mtime_ns)

    def get(self) -> Mapping:
        key = (
            self._signature(_config.config_path()),
            self._signature(_config.fleet_path()),
        )
        now = _clock()
        with self._lock:
            entry = self._entry
        if entry is not None and entry[0] == key and now - entry[1] < PROCESS_CONFIG_TTL_SECONDS:
            return entry[2]
        cfg = _config.load()
        with self._lock:
            # The key was taken BEFORE the load, so a write that lands mid-load bumps the
            # generation and this entry simply never matches again.
            if self._depth > 0:
                self._entry = (key, now, cfg)
        return cfg


_process_memo = _ProcessConfigMemo()


@contextmanager
def process_config_memo() -> Iterator[None]:
    """Opt this process into resolving the effective config once for ``workspace_root`` (see
    :class:`_ProcessConfigMemo`). Re-entrant; the memo is dropped when the outermost scope ends.
    A one-shot CLI verb enters it at the command boundary; a long-lived service never does."""
    _process_memo.enter()
    try:
        yield
    finally:
        _process_memo.exit()


def _effective_config():
    cfg = _scoped_config.get()
    if cfg is not None:
        return cfg
    if _process_memo.enabled:
        return _process_memo.get()
    return _config.load()


def _legacy_root() -> Path:
    """The git-workspace default used before bh acquired an internal clone root."""
    return Path.home() / "workspace"


def _internal_root() -> Path:
    """The bh-owned clone root, kept beside the managed worktree tree."""
    return _config.home() / "ws"


def _legacy_workspace_populated(root: Path) -> bool:
    """Whether *root* contains a real clone or a registered clone rooted there.

    Merely existing, or merely having registrations whose clones live elsewhere, is not
    enough to pin a fresh installation to the legacy external workspace.
    """
    if root.is_dir() and any(root.glob("*/*/*/.git")):
        return True

    try:
        cfg = _effective_config()
    except FileNotFoundError:
        return False
    return any(
        (_config.managed_repo_path(root, entry) / ".git").is_dir()
        for entry in _config.managed_repos(cfg)
    )


def workspace_root() -> str:
    """Return the workspace root using env > config > guarded internal-default precedence."""
    # Blank is unset, never the current working directory.
    root = os.environ.get("GIT_WORKSPACE", "").strip()
    if not root:
        from pydantic import ValidationError

        from .modules.config.contracts import GitWorkspaceConfig

        try:
            cfg = _effective_config()
        except FileNotFoundError:
            cfg = {}
        raw = cfg.get("git_workspace") or {}
        try:
            workspace = GitWorkspaceConfig(mode=raw.get("mode"), root=raw.get("root"))
        except ValidationError as exc:
            raise _config.ConfigError("; ".join(error["msg"] for error in exc.errors())) from exc

        legacy = _legacy_root()
        if workspace.root:
            root = workspace.root
        elif workspace.mode == "internal":
            root = str(_internal_root())
        elif workspace.mode == "external":
            root = str(legacy)
        elif _legacy_workspace_populated(legacy):
            root = str(legacy)
        else:
            root = str(_internal_root())
    try:
        return str(Path(root).expanduser().resolve())
    except OSError:
        return os.path.expanduser(root)


def workspace_mode(root: str | None = None) -> str:
    """Classify the resolved root as bh-owned ``internal`` or operator-owned ``external``."""
    candidate = Path(root if root is not None else workspace_root()).expanduser()
    try:
        candidate = candidate.resolve()
    except OSError:
        pass
    try:
        internal = _internal_root().resolve()
    except OSError:
        internal = _internal_root()
    return "internal" if candidate == internal else "external"


@cache
def workspace_identity(cwd=None):
    """Return (provider, org, repo), or None when outside a managed workspace path.

    MEMOIZED PER PROCESS (bh-z31lc). This forks `git rev-parse --show-toplevel` and was the
    single most-repeated git call on the read path — 29 spawns in one `bh doctor`, most of
    them re-asking about a directory already asked about. A directory's git toplevel does not
    change while bh runs: bh never `os.chdir`s (checked — every verb threads `cwd=` instead),
    and a repo would have to be moved or re-inited underneath a live process to invalidate an
    entry.

    ponytail: process-lifetime cache with no invalidation. Correct for the CLI, where a
    process is one verb. A long-lived host daemon that outlives a `git init` would need
    `workspace_identity.cache_clear()` on that event — there is no such daemon today.
    """
    if cwd is not None and str(cwd) == os.getcwd():
        return workspace_identity()  # the same question as the default, already answered
    res = run(["git", "rev-parse", "--show-toplevel"], check=False, capture=True, cwd=cwd)
    if res.returncode != 0:
        return None
    top = res.stdout.strip()
    root = workspace_root()
    if not top.startswith(root + os.sep):
        return None
    parts = top[len(root) + 1 :].split("/")
    if len(parts) < 3:
        return None
    # provider/org/.../repo — provider first, org second, repo last (matches bdc).
    return parts[0], parts[1], parts[-1]


# ---- per-agent identity + commit signing (for `ws work`) --------------------


def _env_actor() -> str:
    """The seat identity from the environment: `$BH_DEV` (canonical) with `$WS_DEV` and the
    older `$WS_CREW` kept as DEPRECATED aliases, in that fallback order. `BH_DEV` wins when
    set; a bare `WS_DEV`/`WS_CREW` still resolves but emits a one-line deprecation warning
    (removed later per the limn/kkke migration sequencing). Returns '' when none are set."""
    bh_dev = os.environ.get("BH_DEV")
    if bh_dev:
        return bh_dev
    dev = os.environ.get("WS_DEV")
    if dev:
        from . import log  # lazy: identity is imported early; avoid a hard log dependency

        log.get_logger(__name__).warning(
            "deprecated_env_var",
            old="WS_DEV",
            new="BH_DEV",
            hint="set BH_DEV instead — WS_DEV support will be removed later",
        )
        return dev
    crew = os.environ.get("WS_CREW")
    if crew:
        from . import log  # lazy: identity is imported early; avoid a hard log dependency

        log.get_logger(__name__).warning(
            "ws_crew_env_deprecated",
            deprecated="WS_CREW",
            replacement="BH_DEV",
            reason="seat env renamed per the roles/RBAC matrix (crew/ -> dev/) and the bh rebrand",
        )
        return crew
    return ""


def resolve_actor(explicit: str = "", profile_name: str = "", cwd=None) -> str:
    """The seat identity for `bd --actor` and git author.
    Precedence: explicit `--as` > config profile name > $BH_DEV (or deprecated $WS_DEV /
    $WS_CREW) > git user.name > $USER."""
    for cand in (explicit, profile_name, _env_actor()):
        if cand:
            return cand
    res = run(["git", "config", "user.name"], check=False, capture=True, cwd=cwd)
    name = (res.stdout or "").strip() if res.returncode == 0 else ""
    return name or os.environ.get("USER", "unknown")


def stamp(target, name="", email="", signing_key="", sign=False) -> None:
    """Stamp per-worktree git config: author identity, plus SSH commit signing when a key is
    given. Called at claim/assign in *agent* mode. *Supervised* mode passes no key (and the
    caller skips this entirely), so the worktree inherits the human's existing signing setup.

    Writes are **worktree-scoped** (`extensions.worktreeConfig` + `--worktree`): linked
    worktrees otherwise share `$GIT_DIR/config`, so two agents in sibling worktrees would
    clobber each other's identity. With this, each worktree carries its own."""
    # Enabling worktreeConfig is on the shared config (idempotent) — required before --worktree.
    run(["git", "-C", str(target), "config", "extensions.worktreeConfig", "true"], check=False)

    def _wt(*kv):
        run(["git", "-C", str(target), "config", "--worktree", *kv], check=False)

    if name:
        _wt("user.name", name)
    if email:
        _wt("user.email", email)
    if signing_key:
        _wt("gpg.format", "ssh")
        # ~ expands a key *path*; a literal "ssh-ed25519 …" value is left untouched.
        _wt("user.signingkey", os.path.expanduser(signing_key))
        _wt("commit.gpgsign", "true" if sign else "false")
    else:
        _stamp_host_key(_wt)


def _stamp_host_key(_wt) -> None:
    """Signing for an agent seat that has no key OF ITS OWN (bh-y3lp).

    This branch used to pin ``commit.gpgsign=false``, and that reasoning was sound in
    isolation — inheriting the human's global signing would sign with THEIR key under the
    AGENT's name, which is its own, worse, integrity problem. The defect was that the
    alternative it chose collides head-on with a branch rule requiring every commit to be
    signed: a worktree-scoped ``false`` OVERRIDES the human's global ``true``, so every commit
    made in a stamped worktree was unsigned BY CONSTRUCTION, and the merge gate (or, when that
    gate is off, GitHub at push time — 31 commits later) is the first thing to notice.

    Both of those options are wrong. This is the third one the bead names: sign with the
    **host's** key — ``host.yaml``'s per-host ``signing_key``, the key
    :mod:`beadhive.git_identity` publishes into HQ's ``allowed_signers`` and therefore the one
    the fleet already verifies as TRUSTED. The commit is attributed to the seat and signed by
    the machine the seat ran on, which is exactly what happened, and it is signed by
    CONSTRUCTION rather than by whatever a laptop's global config happened to carry.

    A host with no recorded key keeps the original pin: it cannot sign as itself, so falling
    back to the human's key is still the worse trade. That state is loud elsewhere — `bh host
    identity` marries the halves, and `host_provision.status` reports it as a first-class
    check — rather than silently signed under the wrong identity here."""
    from . import host  # lazy: identity is imported early; keep host.yaml IO off that path

    try:
        key = host.signing_key()
    except Exception:  # noqa: BLE001 — an unminted/unreadable host.yaml is "no key", not an error
        key = ""
    if not key:
        _wt("commit.gpgsign", "false")
        return
    _wt("gpg.format", "ssh")
    _wt("user.signingkey", os.path.expanduser(key))
    _wt("commit.gpgsign", "true")
