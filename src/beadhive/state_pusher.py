"""The single pusher, the verbs' side (``hive.sync.single_pusher``, bh-kptl2v).

bh-hfjbtx.3 Recommendation 2 under DECISION bh-8v5mxc's durability contract. Every bead-state
push runs a whole-store ``dolt fsck`` first (7 to 8 minutes on the factory's store), and two
pushes of one store race on an S3 remote that ignores conditional writes. With the key on for a
hive, the host daemon's ``hive.sync`` loop (:mod:`beadhive.hive_sync_loop`) is the ONE pusher of
that hive's store on this host, and the verbs stop pushing:

* :func:`hand_off` — what a lifecycle verb (``submit``, ``assign``, ``finish``, ``close``,
  ``bh hive sync``, the non-writer merge publish) does instead of its push: commit the bead state
  locally (``bd dolt commit``, so the lifecycle history keeps the verb's own commit), mark the
  store unpushed (:func:`beadhive.state_push.note_unpushed`, which ``bh doctor``,
  ``bh hive ready`` and the verb banner report as ``flush pending``) and return. No push, no
  child process. ``immediate`` (``submit``, ``finish``, a durable or ``--await-sync`` ``close``
  and ``bh hive sync``) also requests a flush, which the loop answers at its next poll; without
  it the loop's timer (``auto_push.interval``, ``10m`` when unset) or ``auto_push.max_pending``
  carries the commit, so N verbs inside one interval cost one push. The verb's work backup is
  pushed before any of this, exactly as before (condition 18's ordering). ``bh report`` is not
  among them: it pushes only an uncloned hive's hub cache, which no pusher serves.
* :func:`flush` — an explicit flush: request one and, with ``wait``, block until the loop's push
  that started after the request lands; a failed push or no push within the timeout is returned
  as a failure for the caller to surface. ``bh hive flush``, ``bh hive sync --push``,
  ``just push`` / ``just release`` (through ``bh hive flush --wait``), host retire and
  ``bh host lease release`` use it.

With the key off (the default) :func:`hand_off` answers ``False`` and :func:`flush` answers
``off`` without a registry lookup unless ``hive.sync`` is set somewhere, and every verb pushes
exactly as before, under the per-store lock. The same holds for a checkout the host daemon's
loop does not serve (:func:`_served`: not a registered hive, or no checkout on this host): it
would have no pusher, so its verbs push inline whatever the key says.

The flush handshake is :func:`beadhive.hive_sync_state.request_flush` /
:func:`~beadhive.hive_sync_state.await_flush` (``$BH_HOME/state/hive-sync.json``, keyed by the
hive's prefix, as ``bh work close --await-sync`` already uses it); the unpushed marker is keyed
by the store, with the same key as the push lock.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer

from . import hive_sync_settings, hive_sync_state, registry
from .hive_sync_settings import SyncSettings

#: How long an explicit ``--wait`` flush waits for the pusher by default: a push runs a
#: whole-store fsck (7 to 10 minutes on the factory) and may wait for the store's lock first.
DEFAULT_WAIT_S = 1800
#: How often a waiting flush re-reads the record (the loop itself polls every 5 s).
POLL_S = 2.0

OFF = "off"
FORWARDED = "forwarded"
REQUESTED = "requested"
PUBLISHED = "published"
FAILED = "failed"
TIMEOUT = "timeout"
NO_CHECKOUT = "no-checkout"
#: The loop answered the flush by skipping the hive: this host does not push it (not the writer,
#: e.g. a deposed writer). Not ok: nothing here will publish the state.
NO_PUSHER = "no-pusher"

_OK = frozenset({OFF, FORWARDED, REQUESTED, PUBLISHED, NO_CHECKOUT})


@dataclass(frozen=True)
class Flush:
    """What an explicit flush of one hive came to."""

    hive: str
    state: str
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.state in _OK

    def line(self) -> str:
        name = self.hive or "this hive"
        if self.state == PUBLISHED:
            return f"✓ flushed {name}: {self.detail}"
        if self.state == REQUESTED:
            return (
                f"→ flush of {name} requested; the hive.sync pusher pushes at its next poll "
                f"(`bh hive flush {self.hive} --wait` waits for it)"
            )
        if self.state in (OFF, FORWARDED, NO_CHECKOUT):
            return f"• {name}: {self.detail}"
        return f"✗ flush of {name} {self.state}: {self.detail}"


def _served(cfg, entry: Mapping) -> bool:
    """Whether the host daemon's ``hive.sync`` loop serves ``entry``: the same test as
    :func:`beadhive.hive_sync_loop.live_hives` (a registered hive, HQ excluded, with a prefix and
    a checkout on this host). :func:`registry.entry_for_dir` makes up an entry for a checkout
    that is not registered; no loop pushes that one, so its verbs must push inline."""
    if not entry.get("prefix"):
        return False
    if not any(known is entry or known == entry for known in registry.hives(cfg)):
        return False
    try:
        return Path(registry.hive_dir(entry)).exists()
    except Exception:  # noqa: BLE001 - no checkout here: the loop skips it too
        return False


def _settings(cfg, hive_dir, entry=None) -> tuple[Mapping | None, SyncSettings | None]:
    """The hive's entry and ``hive.sync`` settings, or ``(None, None)``: no ``hive.sync``
    anywhere (no registry lookup at all), or ``hive_dir`` is not a checkout of a hive the host
    daemon's loop serves (:func:`_served`)."""
    if not hive_sync_settings.configured(cfg):
        return None, None
    if entry is None:
        try:
            entry = registry.entry_for_dir(cfg, Path(hive_dir))
        except Exception:  # noqa: BLE001 - an unresolvable directory is not a pusher hive
            return None, None
    if not entry or not _served(cfg, entry):
        return None, None
    return entry, hive_sync_settings.for_entry(entry, cfg)


def enabled(cfg, hive_dir, *, entry=None) -> bool:
    """Whether ``hive.sync.single_pusher`` is on for the hive checkout at ``hive_dir``."""
    _entry, settings = _settings(cfg, hive_dir, entry)
    return settings is not None and settings.single_pusher


def auto_pushes(cfg, hive_dir, *, entry=None) -> bool:
    """Whether this hive's bead state is pushed with nobody asking: ``hive.sync.auto_push`` (which
    ``single_pusher`` implies) on for a checkout the host daemon's loop serves."""
    _entry, settings = _settings(cfg, hive_dir, entry)
    return settings is not None and settings.push_enabled


def _engine(cfg):
    from . import engine

    return engine, engine.get_engine(cfg)


def hand_off(
    cfg,
    hive_dir,
    actor: str,
    message: str,
    *,
    entry=None,
    immediate: bool = False,
    commit: bool = True,
    echo: Callable[..., Any] = typer.echo,
    now: Callable[[], float] = time.time,
    state_path: Path | None = None,
) -> bool:
    """A verb's bead-state push, handed to the single pusher. ``False`` when the key is off for
    this hive, or no loop serves it (:func:`_served`): the caller pushes as before. ``True`` once
    the state is committed locally (when ``commit``) and the store is marked unpushed; with
    ``immediate`` a flush is also requested, which the loop answers at its next poll (otherwise
    its timer or ``max_pending`` carries the commit). Never pushes, never starts a process, never
    raises for a failed commit or an unwritable marker: the push that follows retries the commit
    and its preflight."""
    entry, settings = _settings(cfg, hive_dir, entry)
    if settings is None or not settings.single_pusher:
        return False
    from . import fence_orphan, state_push

    engine, eng = _engine(cfg)
    if engine.forwarded(hive_dir):
        return True  # a forwarded checkout's state is the primary's to publish, as inline
    prefix = str(entry.get("prefix") or "")
    if commit:
        failure = fence_orphan.failed_commit(
            eng.commit_state(hive_dir, actor=actor, message=message)
        )
        if failure:
            echo(
                f"⚠ state commit failed: {failure} — the pusher retries the commit with its push",
                err=True,
            )
    try:
        state_push.note_unpushed(hive_dir, hive=prefix, now=now())
    except OSError as exc:
        echo(f"⚠ could not mark the store unpushed: {exc}", err=True)
    if immediate:
        hive_sync_state.request_flush(prefix, now=now, path=state_path)
        echo(
            "→ state committed; immediate flush requested from the hive.sync pusher "
            f"(hive.sync.single_pusher; `bh hive flush {prefix} --wait` waits for it)"
        )
    else:
        echo(
            "→ state committed; the hive.sync pusher publishes it with its next push "
            "(hive.sync.single_pusher)"
        )
    return True


def _timeout_detail(prefix: str, timeout_s: float, state_path: Path | None) -> str:
    record = hive_sync_state.recorded(prefix, path=state_path)
    push = record.push
    if record.last_error:
        why = f"last error: {record.last_error}"
    elif push is not None and push.status == hive_sync_state.Status.SKIPPED:
        why = f"the daemon does not push this hive here: {push.error}"
    else:
        why = "is the host daemon running?"
    return (
        f"no push within {int(timeout_s)}s ({why}); the state is committed locally and the next "
        "push publishes it"
    )


def flush(
    cfg,
    hive_dir,
    *,
    entry=None,
    wait: bool = True,
    timeout_s: float = DEFAULT_WAIT_S,
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], float] = time.time,
    poll_s: float = POLL_S,
    state_path: Path | None = None,
) -> Flush:
    """Request a flush of the hive checkout at ``hive_dir`` and, with ``wait``, wait for it.

    ``off`` when the key is off (its verbs push inline; nothing is pending for a pusher). With
    ``wait`` the answer is the first push the loop STARTED after the request: ``published``
    when it landed (or found nothing to push), ``failed`` with its error when it failed (the loop
    keeps retrying on its backoff), ``no-pusher`` when the loop answered by skipping the hive
    (this host is not its writer), ``timeout`` when there was none within ``timeout_s``."""
    entry, settings = _settings(cfg, hive_dir, entry)
    prefix = str((entry or {}).get("prefix") or "")
    if settings is None or not settings.single_pusher:
        return Flush(
            prefix, OFF, "hive.sync.single_pusher is off: its verbs push inline; nothing to flush"
        )
    engine, _eng = _engine(cfg)
    if engine.forwarded(hive_dir):
        return Flush(prefix, FORWARDED, "forwarded checkout: the hive's primary publishes it")
    requested = hive_sync_state.request_flush(prefix, now=now, path=state_path)
    if not wait:
        return Flush(prefix, REQUESTED)
    outcome = hive_sync_state.await_flush(
        prefix,
        requested,
        timeout_s=float(timeout_s),
        wait=sleep,
        clock=clock,
        poll_s=poll_s,
        path=state_path,
        fail_fast=True,
    )
    if outcome is None:
        return Flush(prefix, TIMEOUT, _timeout_detail(prefix, timeout_s, state_path))
    if outcome.status == hive_sync_state.Status.SKIPPED:
        return Flush(
            prefix,
            NO_PUSHER,
            f"the daemon does not push this hive here: {outcome.error or 'skipped'}; the state "
            "is committed locally and only this hive's writer publishes it",
        )
    if outcome.status == hive_sync_state.Status.FAILED:
        retry = ""
        if outcome.next_retry_at is not None:
            retry = f"; the pusher retries in {max(0, int(outcome.next_retry_at - now()))}s"
        return Flush(prefix, FAILED, f"{outcome.error or 'push failed'}{retry}")
    target = outcome.target or "the remote"
    what = "nothing was pending" if outcome.status == hive_sync_state.Status.CLEAN else "pushed"
    return Flush(prefix, PUBLISHED, f"{what}; the state is on {target}")


def flush_hive(cfg, hive: str, **kwargs) -> Flush:
    """:func:`flush` for a hive named by prefix or id (``bh host lease release``, host retire).
    ``no-checkout`` when it has no checkout on this host: nothing here to flush."""
    entry = registry.resolve_hive(cfg, hive)
    try:
        hive_dir = Path(registry.hive_dir(entry))
    except Exception:  # noqa: BLE001 - no checkout here: nothing to flush
        hive_dir = None
    if hive_dir is None or not hive_dir.exists():
        return Flush(str(entry.get("prefix") or hive), NO_CHECKOUT, "no checkout on this host")
    return flush(cfg, hive_dir, entry=entry, **kwargs)


def _pusher_anywhere(cfg) -> bool:
    """Whether ``single_pusher`` is on for the fleet default or for any hive in ``cfg``."""
    if not hive_sync_settings.configured(cfg):
        return False
    if hive_sync_settings.for_entry(None, cfg).single_pusher:
        return True
    return any(hive_sync_settings.for_entry(e, cfg).single_pusher for e in registry.hives(cfg))


def flush_cmd(cfg, hive: str = "", *, wait: bool = False, timeout_s: float = DEFAULT_WAIT_S) -> int:
    """``bh hive flush [HIVE] [--wait]``: the operator's explicit flush. Prints one line and
    returns the exit code: 0 when the flush was requested (or landed, with ``--wait``) or there
    is nothing for a pusher to do (key off, forwarded checkout); 1 when the push failed, the
    daemon does not push the hive here, none came within the timeout, or ``hive.sync`` is set and
    no hive was named and cwd is in none.

    With ``single_pusher`` on nowhere in ``cfg`` (fleet default and every hive) no hive can have
    the key on: it answers ``off`` and exits 0 before resolving a hive, so ``just push`` /
    ``just release`` pass from anywhere with the key off."""
    if not _pusher_anywhere(cfg):
        typer.echo(
            f"• {hive or 'this hive'}: hive.sync.single_pusher is off: its verbs push inline; "
            "nothing to flush"
        )
        return 0
    if hive:
        entry = registry.resolve_hive(cfg, hive)
    else:
        entry = registry.current_hive(cfg)
        if entry is None:
            typer.echo("✗ not inside a registered hive: pass HIVE", err=True)
            return 1
    result = flush(cfg, Path(registry.hive_dir(entry)), entry=entry, wait=wait, timeout_s=timeout_s)
    typer.echo(result.line(), err=not result.ok)
    return 0 if result.ok else 1
