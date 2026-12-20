"""Is a store's remote behind its local head? (bh-ilm1ey)

``bh doctor`` and ``bh hive ready`` call this per hive and for HQ. A store is *behind* when it
holds commits its remote lacks and either the oldest unpushed state is older than
``hive.sync.behind_after`` (default ``1d``) or the count reaches ``hive.sync.behind_commits``
(default 20). A store in sync reports nothing.

Two evidence sources, both read-only:

* the commit count, from ``safety.scan`` (``bd federation status``), which pays a network fetch
  and so only runs when ``hive.sync.behind_fetch`` is on (or a caller passes ``fetch=True``, as
  ``bh hq push --dry-run`` does). Without it the count is ``None``: unknown, never zero.
* the age, from the single pusher's flush-pending marker (``state_unpublished.read_pending``,
  absent when the pusher is off: read-tolerant), else the store's last successful push in the
  push log.

Pure apart from the probe and the two file reads; the clock is injected.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from pathlib import Path

from . import state_unpublished
from .modules.config.contracts import sync_duration_seconds

DEFAULT_AFTER = "1d"
DEFAULT_COMMITS = 20
OFF = "off"


@dataclass(frozen=True)
class Behind:
    """One store whose remote lags its local head."""

    store: str
    commits: int | None
    since: datetime.datetime | None
    now: datetime.datetime

    def line(self) -> str:
        n = "unknown commits" if self.commits is None else f"{self.commits} commits"
        if self.since is None:
            return f"{n} unpushed, age unknown"
        days = max(0.0, (self.now - self.since).total_seconds() / 86400)
        return f"{n} unpushed, last push {days:.1f} days ago"


@dataclass(frozen=True)
class Probe:
    """What a store's remote comparison could prove: ``status`` is the ``DoltRefInfo`` label."""

    status: str
    ahead: int = 0
    reason: str = ""


def thresholds(cfg) -> tuple[float | None, int, bool]:
    """``(after_seconds | None when off, commits, fetch)`` from ``hive.sync``; an invalid
    hand-edited value reads as its default."""
    sync = ((cfg or {}).get("hive") or {}).get("sync") or {}
    raw = sync.get("behind_after", DEFAULT_AFTER)
    if raw is None:
        raw = DEFAULT_AFTER
    after: float | None
    if isinstance(raw, str) and raw.strip().lower() == OFF:
        after = None
    else:
        try:
            after = sync_duration_seconds(raw)
        except ValueError:
            after = sync_duration_seconds(DEFAULT_AFTER)
    try:
        commits = int(sync.get("behind_commits", DEFAULT_COMMITS))
        commits = commits if commits >= 1 else DEFAULT_COMMITS
    except (TypeError, ValueError):
        commits = DEFAULT_COMMITS
    return after, commits, sync.get("behind_fetch") is True


def probe(path, *, fetch: bool) -> Probe:
    """Compare ``path``'s store with its remote; never raises."""
    from . import safety

    try:
        ref = safety.scan(path, fetch=fetch).dolt_ref
    except Exception as exc:  # advisory: a probe that cannot answer says so
        return Probe("unknown", 0, str(exc))
    return Probe(ref.status, ref.ahead, ref.reason)


def last_push(store: str, *, log: Path | None = None) -> datetime.datetime | None:
    return state_unpublished.last_success(
        state_unpublished.read_tail(log or state_unpublished.default_log_path()), store
    )


def evaluate(
    cfg,
    *,
    label: str,
    store: str,
    path: Path,
    now: datetime.datetime,
    pending: dict[str, datetime.datetime] | None = None,
    log: Path | None = None,
    probe_fn=None,
) -> Behind | None:
    """The :class:`Behind` finding for one store, or ``None`` when it is in sync, under the
    thresholds, or nothing proves it behind."""
    after, max_commits, fetch = thresholds(cfg)
    if after is None:
        return None
    marks = state_unpublished.read_pending() if pending is None else pending
    unpushed = state_unpublished.current(log=log, store=store, pending=marks, now=now)
    if not fetch and not unpushed:
        return None  # nothing local proves a lag and the fetch is off: no probe, no cost
    found = (probe_fn or probe)(path, fetch=fetch)
    since = unpushed[0].since if unpushed else None
    commits: int | None = found.ahead if found.status in ("ahead", "diverged") else None
    if found.status in ("clean", "behind", "absent", "no-remote"):
        return None  # in sync (or nothing to push to): quiet
    if commits is None and not unpushed:
        return None  # cannot tell and no marker or failure: stay quiet, never guess
    if since is None and commits:
        since = last_push(store, log=log)
    old = since is not None and (now - since).total_seconds() >= after
    many = commits is not None and commits >= max_commits
    if not (old or many):
        return None
    return Behind(label, commits, since, now)
