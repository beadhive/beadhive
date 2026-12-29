"""beadhive.observaloop_env — the per-worktree OTLP endpoint overlay (writer + loader).

Two halves of one mechanism that routes a worktree's ``bh`` telemetry to *its hive's* observaloop
profile endpoint, without teaching the CLI hot path observaloop's surface:

- **WRITER** ``write_worktree_env(worktree_path, profile, endpoint)`` — drops a bh-owned
  ``<worktree>/.bh/observability/otel.env`` (``KEY=VALUE`` lines: ``OTEL_EXPORTER_OTLP_ENDPOINT`` +
  ``BH_OBSERVALOOP_PROFILE`` + optional ``OTEL_RESOURCE_ATTRIBUTES``) and ensures ``.bh/`` is
  gitignored in that worktree (reusing hive's ``.git/info/exclude`` append pattern, but resolving
  the exact exclude path git uses for *this* worktree). Called by Phase C's worktree-create hook
  (and by the loader's self-heal); this module only implements it.

- **LOADER** ``load_worktree_env(cfg)`` — invoked by ``cli._root`` *before* ``otel.init``. The
  COMMON path is a single ``is_file()`` check + at most one small read, with **NO**
  ``beadhive.observaloop`` import: when cwd is a managed (non-``verify-``) worktree and
  ``.bh/observability/otel.env`` exists, its ``KEY=VALUE`` lines are overlaid into
  ``os.environ`` *without*
  clobbering any already-set var. Because ``config.otel_endpoint`` prefers
  ``OTEL_EXPORTER_OTLP_ENDPOINT`` and ``config.observaloop_profile`` reads
  ``BH_OBSERVALOOP_PROFILE``, telemetry then exports to the hive profile with the
  ``observaloop.profile`` attr set — no change to ``otel.init``. Only the SELF-HEAL branch (cache
  missing *and* observaloop enabled) lazily imports ``beadhive.observaloop`` to re-derive the
  profile + resolve the endpoint and (re)write the cache.

Best-effort throughout: every failure degrades to overlay-off; CLI startup is never blocked.
"""

from __future__ import annotations

import os
from pathlib import Path

from .config_consumer_ports import plugin_settings as config

# The bh-owned overlay locations inside a worktree.  The canonical path is checked first;
# the old flat path remains a read-only compatibility input for the documented two-minor
# migration window.  New writers never recreate the legacy spelling.
_ENV_REL = Path(".bh/observability/otel.env")
_LEGACY_ENV_REL = Path(".bh/otel.env")
_GITIGNORE_ENTRY = ".bh/"

# The overlay's env keys. The endpoint + profile are what route telemetry to the hive profile;
# resource attrs are optional extra Resource enrichment (e.g. bh.profile=<name>).
_ENDPOINT_KEY = "OTEL_EXPORTER_OTLP_ENDPOINT"
_PROFILE_KEY = "BH_OBSERVALOOP_PROFILE"
_RESOURCE_KEY = "OTEL_RESOURCE_ATTRIBUTES"


# ---- writer (called by Phase C's create hook; here: implement + unit-test) ---


def write_worktree_env(
    worktree_path, profile: str, endpoint: str, *, resource_attrs: str = ""
) -> Path:
    """Write the canonical per-worktree overlay and locally exclude ``.bh/``.

    Emits ``KEY=VALUE`` lines — ``OTEL_EXPORTER_OTLP_ENDPOINT`` + ``BH_OBSERVALOOP_PROFILE`` always,
    plus ``OTEL_RESOURCE_ATTRIBUTES`` when ``resource_attrs`` is non-empty. Returns the env file
    path. ``.bh/`` is added to the worktree's git exclude so the cache never shows up in
    ``git status``. Best-effort on the exclude (no git / failure simply skips it)."""
    wt = Path(worktree_path)
    env_file = wt / _ENV_REL
    env_file.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{_ENDPOINT_KEY}={endpoint}", f"{_PROFILE_KEY}={profile}"]
    if resource_attrs:
        lines.append(f"{_RESOURCE_KEY}={resource_attrs}")
    env_file.write_text("\n".join(lines) + "\n")
    _git_exclude(wt, _GITIGNORE_ENTRY)
    return env_file


def _git_exclude(worktree_path: Path, entry: str) -> None:
    """Append ``entry`` to the worktree's git exclude file iff absent — hive's ``_git_exclude``
    read-lines/append-if-missing pattern, but resolving the exact path git consults for THIS
    worktree (``git rev-parse --git-path info/exclude``) since a linked worktree's ``.git`` is a
    file, not a dir. Best-effort: no git / resolution failure simply skips (the cache just isn't
    auto-ignored, never an error)."""
    from .run import run

    res = run(
        ["git", "-C", str(worktree_path), "rev-parse", "--git-path", "info/exclude"],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        return
    rel = (res.stdout or "").strip()
    if not rel:
        return
    exclude = Path(rel)
    if not exclude.is_absolute():
        exclude = worktree_path / exclude
    append_exclude(exclude, entry)


def append_exclude(exclude: Path, entry: str) -> None:
    """Add the line ``entry`` to the git exclude file ``exclude`` iff absent, leaving every
    rule already there as it was (the last one may have no newline)."""
    data = exclude.read_bytes() if exclude.exists() else b""
    line = os.fsencode(entry)
    if line in data.splitlines():
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("ab") as fh:
        fh.write((b"\n" if data and not data.endswith(b"\n") else b"") + line + b"\n")


# ---- loader (invoked in cli._root BEFORE otel.init) -------------------------


def load_worktree_env(cfg=None) -> None:
    """Overlay a worktree's observability env before ``otel.init`` (best-effort).

    COMMON path — cache present and well-formed, or not a managed worktree, or observaloop off —
    is a single ``is_file()`` check + at most one small read, with **NO** ``beadhive.observaloop``
    import. Only the self-heal branch (cache missing OR holding a scheme-less endpoint, AND
    observaloop enabled) imports observaloop. Never raises: any failure degrades to overlay-off so
    the CLI starts regardless.

    A cache HIT is not automatically trusted: an overlay written before bh-jdopc carries a
    scheme-less ``host:port`` that silently disables the exporter, and because the file EXISTS the
    old cache-miss-only heal could never correct it. ``_endpoint_is_stale`` re-routes exactly that
    shape through the heal so a stale overlay is regenerated in place rather than honoured forever.
    The check is a substring test on an already-read file — no extra I/O, no import."""
    try:
        # This runs on every command's startup and the worktree module's import tree costs about
        # 0.25 s: outside the shadow root there is no overlay, so skip it there (bh-lwz8a).
        if config.root_containing(Path.cwd(), cfg) is None:
            return
        from . import worktree

        wt_dir = worktree.cwd_worktree_dir(cfg)
        if wt_dir is None:
            return  # main clone or outside the shadow root — no per-worktree overlay
        if wt_dir.name.startswith(worktree.VERIFY_LEAF_PREFIX):
            return  # ephemeral verify- clean-checkout worktree — not a seat, never overlaid
        canonical = wt_dir / _ENV_REL
        legacy = wt_dir / _LEGACY_ENV_REL
        if canonical.is_file():
            if not _endpoint_is_stale(canonical):
                _apply_env(canonical)  # common path: one read, no observaloop import
                return
            # A present canonical file is authoritative even when stale.  Never revive an older
            # legacy endpoint behind it; heal the canonical cache in place instead.
            _self_heal(cfg, wt_dir, canonical)
            return
        if legacy.is_file() and not _endpoint_is_stale(legacy):
            _apply_env(legacy)  # read-only compatibility fallback; new writes remain canonical
            return
        _self_heal(cfg, wt_dir, canonical)  # cache miss/stale — observaloop-touching branch
    except Exception:
        pass  # best-effort: never block CLI startup on the overlay


def _endpoint_is_stale(env_file: Path) -> bool:
    """True when the overlay's ``OTEL_EXPORTER_OTLP_ENDPOINT`` carries no URL scheme.

    That is the pre-bh-jdopc shape (``localhost:4321``). It makes the OTel gRPC exporter open a
    SECURE channel against a plaintext collector and drop everything, so an overlay holding it is
    worse than no overlay at all — and its mere existence used to suppress the heal that would fix
    it. Anything with a scheme is left alone; a malformed or unreadable file reports NOT stale so
    the caller's normal path (and its own try/except) still governs, rather than this check turning
    a parse problem into a forced observaloop import on every invocation."""
    try:
        for raw in env_file.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            if key.strip() == _ENDPOINT_KEY:
                return "://" not in value.strip()
    except OSError:
        return False
    return False


def _apply_env(env_file: Path) -> None:
    """Parse ``KEY=VALUE`` lines and set each in ``os.environ`` WITHOUT overwriting an already-set
    var (a real env / -e flag always wins the overlay). Blank lines, ``#`` comments, and lines
    without ``=`` are skipped."""
    for raw in env_file.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip()


def _self_heal(cfg, wt_dir: Path, env_file: Path) -> None:
    """Cache miss or stale cache: when observaloop is enabled AND available, re-derive the hive
    profile, confirm its collector is actually RUNNING, then (re)write the cache and load it. The
    ONLY branch that imports ``beadhive.observaloop`` — gated on ``observaloop_enabled`` (which
    already requires otel on) so the off-path returns before any observaloop import. Best-effort:
    any missing piece → no overlay.

    THE LIVENESS CHECK IS THE POINT (bh-nm1tu). ``endpoint_for`` resolves against the profile
    MANIFEST, and ``ensure_profile`` will happily create a manifest without any container ever
    being started — so this function used to bake a dead address into a durable overlay and, worse,
    the overlay's own existence meant self-heal would never fire again to correct it. One failed
    ``profile_up`` produced a worktree permanently pointed at a port with nothing behind it.

    WRITING NOTHING IS THE CORRECT DEGRADATION, not writing a hopeful address. With no overlay the
    next invocation retries the heal; with a dead overlay it never does. bh keeps working either
    way — telemetry is best-effort — so the only thing lost by declining to write is a file that
    was actively lying."""
    cfg = cfg if cfg is not None else config.load()
    if not config.observaloop_enabled(cfg):
        return  # observaloop off → quick check, no observaloop import
    profile = config.observaloop_profile_name(cfg, _entry_for(cfg, wt_dir))
    if not profile:
        return
    from . import observaloop  # lazy: confine observaloop's surface to the self-heal branch

    if not observaloop.is_available(cfg):
        return
    if not _collector_running(observaloop, profile, cfg):
        return  # no live collector → no overlay, so the next invocation heals again
    endpoint = observaloop.endpoint_for(profile, config.otel_protocol(cfg), cfg)
    if not endpoint:
        return
    write_worktree_env(wt_dir, profile, endpoint)
    _apply_env(env_file)


def _collector_running(observaloop, profile: str, cfg) -> bool:
    """True when ``profile``'s collector is up, bringing it up ONCE if it is not.

    Ordered status-then-up rather than up-then-status: ``up`` is the expensive call (it can pull
    and start a container) and the overwhelmingly common case is a collector already running, so
    paying a cheap status read first keeps the hot path cheap. The single retry exists because the
    genuine first-run case — profile created, never started — is exactly what stranded 24 worktrees;
    it is one attempt, never a loop, so a host that cannot run containers at all (no docker socket,
    denied permissions) degrades to no-overlay after one try instead of re-attempting on every
    CLI invocation forever."""
    status = observaloop.profile_status(profile, cfg)
    if isinstance(status, dict) and status.get("running"):
        return True
    observaloop.up(profile, cfg)
    status = observaloop.profile_status(profile, cfg)
    return bool(isinstance(status, dict) and status.get("running"))


def _entry_for(cfg, wt_dir: Path) -> dict:
    """The ``managed_repos`` entry whose triplet owns ``wt_dir`` (the three path segments before the
    leaf in ``<root>/<provider>/<org>/<repo>/<leaf>``), or a synthesized ``{prefix: repo}`` entry
    when the repo isn't registered (mirrors ``worktree._entry_for_path``'s fallback). Feeds
    ``config.observaloop_profile_name`` to name the hive profile."""
    provider, org, repo = wt_dir.parts[-4:-1]
    for e in config.managed_repos(cfg):
        # Env derivation must never crash a command: a triplet-less entry is skipped and the
        # synthesized entry below is used instead (bh-s5721).
        if not all(e.get(k) for k in ("provider", "org", "repo")):
            continue
        if (str(e["provider"]), str(e["org"]), str(e["repo"])) == (provider, org, repo):
            return e
    return {"provider": provider, "org": org, "repo": repo, "prefix": repo}
