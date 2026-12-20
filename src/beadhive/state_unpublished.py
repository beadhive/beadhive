"""Is this host's bead state published? A cheap read of the one push log (bh-aagebe).

Every bead-state push through ``Engine.push_state`` appends one outcome line to
``<bh home>/logs/state-push.log`` (:func:`beadhive.state_push.record`). The log is the whole
data source here: a store is *unpublished* from its first failed push after its last
successful one until the next success, so a verb can say so without a dolt call, a server
start or a store open. Only the log tail is read.

``pending`` is the single pusher's seam (``hive.sync.single_pusher``, bh-kptl2v): a mapping of
store key to the time its oldest not-yet-pushed commit was made. A store that is pending but has
no failed push is reported as ``flush pending`` from that time, and a failure streak that began
later keeps the older pending time. Unless a caller passes it, it is read from the pusher's
unpushed markers, ``<bh home>/run/state-push/<store key>.flush.json``
(:func:`beadhive.state_push.note_unpushed`; :func:`read_pending`), which exist only while that key
is on and a verb has committed state no push has carried yet.

Pure apart from :func:`read_tail`, :func:`read_pending` and the two default paths; no dolt, git
or bd.
"""

from __future__ import annotations

import datetime
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .config_consumer_ports import work_settings as config
from .modules.config.contracts import sync_duration_seconds

#: Same file as :data:`beadhive.state_push.LOG_NAME` (a test pins them together); named here so
#: a verb's banner does not import the engine.
LOG_NAME = "state-push.log"
#: Same as :data:`beadhive.state_push.FLUSH_SUFFIX` and its ``lock_dir`` (a test pins them).
FLUSH_SUFFIX = ".flush.json"
#: How much of the log's end is read. A failure streak that began before it reads as starting
#: at the oldest failure in the tail (a lower bound on how long the state has been unpublished).
TAIL_BYTES = 256 * 1024
#: The banner appears once the state has been unpublished for this many push intervals.
DEFAULT_INTERVALS = 2
OFF = "off"

_LINE = re.compile(
    r"^(?P<at>\S+) pid=\d+ (?P<mark>✓|⚠) state push(?:ed| failed).*?"
    r" store=(?P<store>[0-9a-f]+)(?:: (?P<error>.*))?$"
)


@dataclass(frozen=True)
class Unpublished:
    """One store whose latest bead state has not reached its remote."""

    store: str
    since: datetime.datetime
    error: str = ""

    def line(self) -> str:
        stamp = self.since.astimezone(datetime.UTC).isoformat(timespec="seconds")
        return f"state unpublished since {stamp} ({self.error or 'flush pending'})"


def default_log_path() -> Path:
    return config.home() / "logs" / LOG_NAME


def default_marker_dir() -> Path:
    return config.home() / "run" / "state-push"


def read_pending(directory: Path | None = None) -> dict[str, datetime.datetime]:
    """The single pusher's unpushed markers: store key → its oldest unpushed commit (UTC).
    ``{}`` when there are none or they cannot be read."""
    found: dict[str, datetime.datetime] = {}
    try:
        paths = sorted((directory or default_marker_dir()).glob(f"*{FLUSH_SUFFIX}"))
    except OSError:
        return found
    for path in paths:
        try:
            since = json.loads(path.read_text(encoding="utf-8")).get("since")
            found[path.name.removesuffix(FLUSH_SUFFIX)] = datetime.datetime.fromtimestamp(
                float(since), datetime.UTC
            )
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            continue
    return found


def read_tail(path: Path, limit: int = TAIL_BYTES) -> list[str]:
    """The log's last lines (at most ``limit`` bytes), or ``[]`` when it cannot be read."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            data = fh.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > limit and lines else lines


def _when(text: str) -> datetime.datetime | None:
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


def find(
    lines: Iterable[str],
    *,
    store: str | None = None,
    pending: Mapping[str, datetime.datetime] | None = None,
) -> list[Unpublished]:
    """The stores (all, or just ``store``) whose newest push outcome is a failure, or that have
    a ``pending`` flush no later success covers. Oldest first. A success clears a store."""
    streak: dict[str, Unpublished] = {}
    last_ok: dict[str, datetime.datetime] = {}
    for raw in lines:
        m = _LINE.match(raw)
        at = _when(m["at"]) if m else None
        if m is None or at is None or (store is not None and m["store"] != store):
            continue
        key = m["store"]
        if m["mark"] == "✓":
            streak.pop(key, None)
            last_ok[key] = at
        elif key not in streak:
            streak[key] = Unpublished(key, at, (m["error"] or "").strip())
        else:
            streak[key] = Unpublished(key, streak[key].since, (m["error"] or "").strip())
    for key, since in (pending or {}).items():
        if store is not None and key != store:
            continue
        if key in last_ok and last_ok[key] >= since:
            continue
        have = streak.get(key)
        if have is None:
            streak[key] = Unpublished(key, since)
        elif since < have.since:
            streak[key] = Unpublished(key, since, have.error)
    return sorted(streak.values(), key=lambda u: u.since)


def last_success(lines: Iterable[str], store: str) -> datetime.datetime | None:
    """When ``store``'s newest successful push was recorded in ``lines``, else ``None``."""
    found: datetime.datetime | None = None
    for raw in lines:
        m = _LINE.match(raw)
        if m is None or m["mark"] != "✓" or m["store"] != store:
            continue
        at = _when(m["at"])
        if at is not None and (found is None or at > found):
            found = at
    return found


def current(
    *,
    log: Path | None = None,
    store: str | None = None,
    pending: Mapping[str, datetime.datetime] | None = None,
    older_than: float = 0.0,
    now: datetime.datetime | None = None,
) -> list[Unpublished]:
    """:func:`find` over the push log's tail, keeping only state unpublished for at least
    ``older_than`` seconds. ``pending`` defaults to :func:`read_pending`."""
    if pending is None:
        pending = read_pending()
    found = find(read_tail(log or default_log_path()), store=store, pending=pending)
    if older_than <= 0:
        return found
    cutoff = (now or datetime.datetime.now(datetime.UTC)) - datetime.timedelta(seconds=older_than)
    return [u for u in found if u.since <= cutoff]


def threshold_seconds(cfg) -> float | None:
    """Seconds the state must stay unpublished before the banner shows, from
    ``hive.sync.unpublished_after`` (default two ``hive.sync.auto_push.interval``s, ``10m`` each
    when unset with ``single_pusher`` on); ``None`` when set to ``off``. An invalid hand-edited
    value reads as the default.

    The default follows the longest push interval of the fleet and of every hive with
    ``single_pusher`` on in its own ``hive.sync`` (a pusher hive's commits wait for its own
    timer, so the banner must not fire before that hive's two intervals have passed)."""
    sync = ((cfg or {}).get("hive") or {}).get("sync") or {}
    raw = sync.get("unpublished_after")
    if isinstance(raw, str) and raw.strip().lower() == OFF:
        return None
    if raw is not None:
        try:
            return sync_duration_seconds(raw)
        except ValueError:
            pass
    from . import hive_sync_settings

    intervals = [hive_sync_settings.resolve(sync).push_interval_s]
    for entry in (cfg or {}).get("managed_repos") or ():
        own = ((entry or {}).get("hive") or {}).get("sync") if isinstance(entry, dict) else None
        if not own:
            continue
        settings = hive_sync_settings.resolve(sync, own)
        if settings.single_pusher:
            intervals.append(settings.push_interval_s)
    return DEFAULT_INTERVALS * max(intervals)


def banner(cfg, *, log: Path | None = None, now: datetime.datetime | None = None) -> str | None:
    """The one-line banner for the oldest store unpublished past the threshold, else ``None``."""
    after = threshold_seconds(cfg)
    if after is None:
        return None
    found = current(log=log, older_than=after, now=now)
    return f"⚠ {found[0].line()}" if found else None
