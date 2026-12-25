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
4. a pull succeeded on this store for exactly this ``bh_writer`` row and HQ record, and local
   ``main`` still descends from the head that pull left (no restore, reset or re-clone since).

Anything else, including any read that fails, pulls. The record of the last successful pull is
``<bh home>/run/state-pull/<store key>.json``
(:func:`beadhive.state_push.pull_record_path`). It is removed before a pull starts, so a crashed
or failed pull leaves none, and on a failed state push.

Not covered: a ``main`` pushed by something outside the writer fence (a raw ``bd dolt push`` of
a tool that neither adopts nor obeys the guard). The next push then fails and removes the record.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

_log = logging.getLogger(__name__)

RECORD_VERSION = 1
SKIP_LINE = (
    "→ state pull skipped: this host is the hive's writer and the remote can hold nothing new "
    "(work.state_pull: auto; `always` pulls every time)"
)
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

    frame: str
    epoch: int
    revision: str
    #: The revision of the HQ lease record read BEFORE that pull.
    lease: str
    #: Local ``main``'s head after it.
    head: str


def read_record(path: Path) -> Record | None:
    """The store's record, or ``None`` when it is missing, unreadable or not one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.pop("version") != RECORD_VERSION:
            return None
        record = Record(**data)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return None
    texts = (record.frame, record.revision, record.lease, record.head)
    if not all(isinstance(t, str) and t for t in texts) or type(record.epoch) is not int:
        return None
    return record if _HASH.fullmatch(record.head) else None


def forget(path: Path) -> bool:
    """Drop the store's record, so the next decision pulls. ``False`` if one may remain."""
    try:
        path.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError):
        return False
    return True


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
    #: ``(main, prefix, since="")`` -> ``(head of local main, whether it descends from since)``.
    head: Callable[..., tuple[str, bool]]
    #: ``(prefix)`` -> ``(record revision, frame, epoch)`` of the HQ lease, read live.
    lease: Callable[[str], tuple[str, str, int] | None]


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

    def succeeded(self) -> None:
        """Record the pull, if this frame still holds the same ``bh_writer`` row it held when
        the pull began. The HQ record saved is the one read before the pull."""
        if self.writer is None or self.reads is None or self.record is None:
            return
        try:
            if self.reads.writer(self.cfg, self.main) != self.writer:
                return
            head, _ = self.reads.head(self.main, self.writer.prefix)
            if _HASH.fullmatch(head):
                w = self.writer
                _write_record(self.record, Record(w.frame, w.epoch, w.revision, self.lease, head))
        except Exception as exc:  # noqa: BLE001 - no record only means the next claim pulls
            _debug("record", exc)


def _debug(step: str, exc: BaseException) -> None:
    _log.debug("state pull proof: %s failed: %.300s", step, exc)


def gate(cfg, main: Path, record: Path, reads: Reads) -> Gate:
    """Decide whether this refresh of ``main`` may be skipped, against the store's ``record``
    file. Never raises: an unreadable input pulls."""
    pull = Gate(skip=False)
    try:
        last = read_record(record)
        writer = reads.writer(cfg, main)
        live = None if writer is None else reads.lease(writer.prefix)
        if writer is None or live is None or live[1:] != (writer.frame, writer.epoch):
            forget(record)
            return pull
        if last is not None and _still_holds(last, main, writer, live[0], reads):
            return Gate(skip=True)
        # removed before the pull: a crashed or failed one must leave none behind
        if not forget(record):
            return pull
        return Gate(False, cfg, main, record, writer, live[0], reads)
    except Exception as exc:  # noqa: BLE001 - any doubt pulls
        _debug("decide", exc)
        forget(record)
        return pull


def _still_holds(record: Record, main: Path, writer: Writer, lease: str, reads: Reads) -> bool:
    seen = (record.frame, record.epoch, record.revision, record.lease)
    if seen != (writer.frame, writer.epoch, writer.revision, lease):
        return False
    _head, descends = reads.head(main, writer.prefix, record.head)
    return descends
