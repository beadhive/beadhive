"""When may claim, resume and next skip their ``bd dolt pull`` (bh-izfwlg)?

The pull is a refresh, not a lock: what makes a claim exclusive is ``bd update --claim``, atomic
inside one database. A pull may be skipped only when it can bring nothing new, which
``work.state_pull: auto`` accepts only when **all** of these are proven on this call:

1. the hive is single-writer (its effective write policy is not ``open``) and this checkout
   does not forward;
2. the local ``bh_writer`` (the writer fence) names this frame;
3. the HQ lease, read now, still names this frame at that epoch and is the same record the last
   pull saw. The local fence alone cannot show a takeover, because the new writer's bump reaches
   this store only by a pull; every adopt moves the HQ record before it bumps the data
   (:mod:`beadhive.writer_adopt`);
4. a pull succeeded on this store for exactly this ``bh_writer`` row and HQ record, from the
   remote it names now, and local ``main`` still contains the record's head: what that pull
   left, moved forward to what each later push sent (:func:`push_sent`). A store put back to any
   point before the last push does not contain it;
5. no push of the store is in flight, or was interrupted (:func:`push_window`);
6. the host has not rebooted since that pull (its boot id is readable and the record's), and
   local ``main`` contains the ``origin/main`` tracking ref as it stands now.

Anything else, including any read that fails, pulls. The record of the last successful pull is
``<bh home>/run/state-pull/<store key>.json``
(:func:`beadhive.state_push.pull_record_path`). It is removed before a pull starts, so a crashed
or failed pull leaves none, and on a failed push, a restore, and any push whose sent head cannot
be read back (the fence's own movers and ``bh bd dolt push``).

Not covered, because nothing on the host can show it: a restore without a reboot that puts the
record back with the store (a memory snapshot, or copying the bd data and the bh home back), and
a push made outside ``bh`` (a raw ``bd dolt push``) followed by a restore that bypasses ``bh``
and puts the old tracking ref back too. See docs/CONFIGURATION.md,
``work.state_pull``.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, replace
from pathlib import Path

_log = logging.getLogger(__name__)

RECORD_VERSION = 3
SKIP_LINE = (
    "→ state pull skipped: this host is the hive's writer and the remote can hold nothing new "
    "(work.state_pull: auto; `always` pulls every time)"
)
#: The ref a push leaves naming what it sent.
TRACKING = "origin/main"
_HASH = re.compile(r"[0-9a-v]{32}")


@dataclass(frozen=True)
class Writer:
    """The local ``bh_writer`` row of a hive this frame writes."""

    prefix: str
    frame: str
    epoch: int
    revision: str


@dataclass(frozen=True)
class Record:
    """What held when the last successful pull of a store ran."""

    prefix: str
    frame: str
    epoch: int
    revision: str
    #: The revision of the HQ lease record read BEFORE that pull.
    lease: str
    #: A head local ``main`` must still contain: its own after that pull, then what was pushed.
    head: str
    #: The remote pulled from, with credentials masked.
    remote: str
    #: The host's boot id when it was pulled.
    boot: str


@dataclass(frozen=True)
class Head:
    """One read of the store."""

    #: The head of the ref asked about.
    head: str
    #: Whether it contains the ``since`` commit (``True`` when none was named).
    descends: bool
    #: The ``origin`` remote's URL with credentials masked, or ``""``.
    remote: str
    #: Whether the ref asked about contains the ``origin/main`` tracking ref.
    tracked: bool


def read_record(path: Path) -> Record | None:
    """The store's record, or ``None`` when it is missing, unreadable or not one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.pop("version") != RECORD_VERSION:
            return None
        record = Record(**data)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return None
    r = record
    texts = (r.prefix, r.frame, r.revision, r.lease, r.head, r.remote, r.boot)
    if not all(isinstance(t, str) and t for t in texts) or type(record.epoch) is not int:
        return None
    return record if _HASH.fullmatch(record.head) else None


@contextlib.contextmanager
def _held(path: Path) -> Iterator[None]:
    """Serialise changes to one record, so that an update never restores a removed one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def forget(path: Path) -> bool:
    """Drop the store's record, so the next decision pulls. ``False`` if one may remain."""
    try:
        with _held(path):
            path.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def _marker(path: Path) -> Path:
    return path.with_suffix(".pushing")


@contextlib.contextmanager
def push_window(path: Path) -> Iterator[None]:
    """Around one push of the record's store, under its push lock. While the marker stands no
    claim skips; a killed push leaves it, until a later push completes."""
    marker = _marker(path)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        forget(path)
    try:
        yield
    except BaseException:
        forget(path)
        raise
    finally:
        with contextlib.suppress(OSError):
            marker.unlink(missing_ok=True)


def push_sent(path: Path, main: Path, head: Callable[..., Head], before: str) -> None:
    """A push of ``main`` succeeded: move the record's head forward to what was sent, which the
    remote-tracking ref names. ``before`` is local ``main`` as the push began. It never creates
    a record and never moves one back; when the sent head is in doubt the record is removed."""
    try:
        with _held(path):
            record = read_record(path)
            if record is None:
                return
            if before:
                sent = head(main, record.prefix, before, TRACKING)
                if sent.descends and sent.remote == record.remote and _HASH.fullmatch(sent.head):
                    if head(main, record.prefix, record.head, sent.head).descends:
                        _write_record(path, replace(record, head=sent.head))
                    return
            path.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001 - any doubt removes the record
        _debug("advance", exc)
        forget(path)


def _write_record(path: Path, record: Record) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as sink:
        json.dump({"version": RECORD_VERSION, **asdict(record)}, sink)
    os.replace(temp, path)


@dataclass(frozen=True)
class Reads:
    """The three reads the proof needs, injectable so tests use fakes."""

    #: ``(cfg, main)`` -> the writer row, when this hive is single-writer and written here.
    writer: Callable[..., Writer | None]
    #: ``(main, prefix, since="", ref="main")`` -> :class:`Head`.
    head: Callable[..., Head]
    #: ``(prefix)`` -> ``(record revision, frame, epoch)`` of the HQ lease, read live.
    lease: Callable[[str], tuple[str, str, int] | None]
    #: ``()`` -> the host's boot id, or ``""`` where it cannot be read.
    boot: Callable[[], str]


@dataclass(frozen=True)
class Gate:
    """The decision for one refresh. ``skip``: do not pull. Otherwise call :meth:`succeeded`
    after a pull that returned success. ``writer`` unset: nothing to record."""

    skip: bool
    cfg: object = None
    main: Path | None = None
    record: Path | None = None
    writer: Writer | None = None
    lease: str = ""
    reads: Reads | None = None
    boot: str = ""

    def succeeded(self) -> None:
        """Record the pull, if this frame still holds the same ``bh_writer`` row it held when
        the pull began. The HQ record saved is the one read before the pull."""
        if self.writer is None or self.reads is None or self.record is None:
            return
        try:
            if self.reads.writer(self.cfg, self.main) != self.writer:
                return
            w = self.writer
            now = self.reads.head(self.main, w.prefix)
            if now.remote and _HASH.fullmatch(now.head):
                record = Record(
                    w.prefix,
                    w.frame,
                    w.epoch,
                    w.revision,
                    self.lease,
                    now.head,
                    now.remote,
                    self.boot,
                )
                with _held(self.record):
                    _write_record(self.record, record)
        except Exception as exc:  # noqa: BLE001 - no record only means the next claim pulls
            _debug("record", exc)


def _debug(step: str, exc: BaseException) -> None:
    _log.debug("state pull proof: %s failed: %.300s", step, exc)


def gate(cfg, main: Path, record: Path, reads: Reads, *, force: bool = False) -> Gate:
    """Decide whether this refresh of ``main`` may be skipped (never with ``force``), against
    the store's ``record`` file. Never raises: an unreadable input pulls."""
    pull = Gate(skip=False)
    try:
        last = read_record(record)
        boot = reads.boot()
        writer = reads.writer(cfg, main) if boot else None
        live = None if writer is None else reads.lease(writer.prefix)
        if writer is None or live is None or live[1:] != (writer.frame, writer.epoch):
            forget(record)
            return pull
        pushing = _marker(record).exists()
        if (
            not force
            and last is not None
            and not pushing
            and _still_holds(last, main, writer, live[0], boot, reads)
        ):
            return Gate(skip=True)
        # removed before the pull: a crashed or failed one must leave none behind
        if not forget(record):
            return pull
        return Gate(False, cfg, main, record, writer, live[0], reads, boot)
    except Exception as exc:  # noqa: BLE001 - any doubt pulls
        _debug("decide", exc)
        forget(record)
        return pull


def _still_holds(
    record: Record, main: Path, writer: Writer, lease: str, boot: str, reads: Reads
) -> bool:
    seen = (record.prefix, record.frame, record.epoch, record.revision, record.lease, record.boot)
    if seen != (writer.prefix, writer.frame, writer.epoch, writer.revision, lease, boot):
        return False
    now = reads.head(main, writer.prefix, record.head)
    return now.descends and now.tracked and now.remote == record.remote
