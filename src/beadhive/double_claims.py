"""Double claims found by the writer's frame-ref merge: a bead comment and a doctor count.

Two frames of an ``open`` hive can claim one bead on their own replicas before either sees the
other's claim.  The writer's frame-ref merge finds it (``frame_merge.DoubleClaim``,
bh-sfp9o.5) and holds the ref; this module reports it (D4: reported, never refused):

* one **bead comment** naming every claiming frame and where its claim lives, written once per
  bead and frame set — a merge seen again (a re-run, a retry) writes nothing and counts nothing;
  a later pass that finds MORE frames on the same bead extends the entry with one follow-up
  comment and no second count;
* one **ledger entry** per bead and frame set (``$BH_HOME/state/double-claims.json``), which
  ``bh doctor`` counts per hive over ``hive.readiness_window``.  An entry older than the window
  is no longer counted; its bead comment stays.

When one pass reports a bead more than once (three frames: ``main`` holds A, the refs of B and C
each conflict), the holders merge into one frame set: one comment, one count.  A comment that
fails to post is not ledgered, so the next merge retries it.
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib
import json
import os
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from . import log

__all__ = ["LEDGER", "comment_text", "counts", "report"]

LEDGER = "double-claims.json"

#: ``comment(bead, text) -> None``; raises on failure.
Commenter = Callable[[str, str], None]


def _ledger_path() -> Path | None:
    try:
        return Path(importlib.import_module("beadhive.config").home()) / "state" / LEDGER
    except Exception:  # noqa: BLE001 - no home: nothing is recorded
        return None


@contextlib.contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path.with_name(f"{path.name}.lock"), "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: Mapping) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def comment_text(bead: str, where: Mapping[str, str], *, added: Iterable[str] = ()) -> str:
    """The bead comment: every claiming frame by name with where its claim lives (``main`` or its
    frame ref).  `added` names frames that joined an already reported double claim."""
    names = sorted(where)
    held = ", ".join(f"{name} on {where[name]}" for name in names)
    if added:
        return (
            f"bh: double claim on {bead} now also held by {', '.join(sorted(added))}: "
            f"{len(names)} frames in all ({held}). Not refused: resolve with "
            "`bh hive frames resolve` (take main or the frame)."
        )
    return (
        f"bh: double claim on {bead}: claimed by {len(names)} frames ({held}) before any saw the "
        "others' claims; found by the writer's frame-ref merge. Not refused: resolve with "
        "`bh hive frames resolve` (take main or the frame)."
    )


def _group(claims: Iterable) -> dict[str, dict[str, str]]:
    """``{bead: {holder: where its claim lives}}`` over one pass's double claims."""
    out: dict[str, dict[str, str]] = {}
    for claim in claims:
        if not claim.bead:
            continue
        where = out.setdefault(claim.bead, {})
        if claim.main_holder:
            where.setdefault(claim.main_holder, "main")
        if claim.frame_holder:
            where.setdefault(
                claim.frame_holder, f"refs/dolt/frame/{claim.frame}" if claim.frame else "?"
            )
    return out


def _holders(entry: object) -> frozenset[str]:
    holders = entry.get("holders") if isinstance(entry, Mapping) else None
    return frozenset(str(h) for h in holders) if isinstance(holders, list) else frozenset()


def _plan(entries: Mapping, bead: str, holders: frozenset[str]) -> tuple[str, str | None]:
    """``(action, key of the entry it extends)``: ``skip`` (a ledgered entry already covers these
    holders), ``extend`` (they are a strict superset of one) or ``new``."""
    extended = None
    for key, entry in entries.items():
        if not isinstance(entry, Mapping) or entry.get("bead") != bead:
            continue
        known = _holders(entry)
        if holders <= known:
            return "skip", None
        if known < holders and extended is None:
            extended = key
    return ("extend", extended) if extended else ("new", None)


def report(
    hive: str,
    claims: Iterable,
    *,
    comment: Commenter,
    now: Callable[[], float] = time.time,
    path: Path | None = None,
) -> list[str]:
    """Comment on and ledger each newly seen double claim; returns the beads reported now.

    Idempotent per bead and frame set; a later pass that finds more frames on the same bead
    extends its ledger entry (one follow-up comment, the original ``at``, no second count).
    Comments are posted without the ledger lock held.  Never raises: a failed comment leaves the
    ledger untouched (retried by the next merge) and is logged."""
    path = path or _ledger_path()
    if path is None:
        return []
    groups = _group(claims)
    if not groups:
        return []
    reported: list[str] = []
    try:
        with _locked(path):
            entries = dict(_read(path).get(hive) or {})
        todo = []
        for bead, where in sorted(groups.items()):
            action, key = _plan(entries, bead, frozenset(where))
            if action != "skip":
                todo.append((bead, where, action, key))
        posted = []
        for bead, where, action, key in todo:
            added = sorted(set(where) - _holders(entries.get(key))) if action == "extend" else ()
            try:
                comment(bead, comment_text(bead, where, added=added))
            except Exception as exc:  # noqa: BLE001 - reporting never fails the merge
                log.get_logger(__name__).warning(
                    "double_claim_comment_failed", hive=hive, bead=bead, error=str(exc)
                )
                continue
            posted.append((bead, where, action, key))
        if not posted:
            return []
        with _locked(path):
            data = _read(path)
            current = data.setdefault(hive, {})
            for bead, where, action, key in posted:
                old = current.pop(key, None) if action == "extend" else None
                old = old if isinstance(old, Mapping) else {}
                holders = sorted(set(where) | _holders(old))
                current[f"{bead}|{'|'.join(holders)}"] = {
                    "at": old.get("at", now()),
                    "bead": bead,
                    "holders": holders,
                    "frames": sorted(
                        {w.rsplit("/", 1)[-1] for w in where.values() if w != "main"}
                        | set(old.get("frames", []))
                    ),
                }
                reported.append(bead)
            _write(path, data)
    except OSError as exc:
        log.get_logger(__name__).warning("double_claims_unrecorded", error=str(exc))
    return reported


def _at(entry: Mapping) -> float:
    try:
        return float(entry.get("at") or 0)
    except (TypeError, ValueError):  # a hand-edited ledger: counted as ancient, never a crash
        return 0.0


def counts(
    window_s: int, *, now: Callable[[], float] = time.time, path: Path | None = None
) -> dict[str, int]:
    """Double claims per hive first reported within the last `window_s` seconds."""
    path = path or _ledger_path()
    if path is None:
        return {}
    cutoff = now() - window_s
    out: dict[str, int] = {}
    for hive, entries in _read(path).items():
        if not isinstance(entries, Mapping):
            continue
        n = sum(
            1 for entry in entries.values() if isinstance(entry, Mapping) and _at(entry) >= cutoff
        )
        if n:
            out[str(hive)] = n
    return out


def bd_commenter(hive_dir: Path) -> Commenter:
    """The real commenter: ``bd comments add`` on the writer's hive data."""

    def post(bead: str, text: str) -> None:
        from . import bd, bd_cli

        routes = bd_cli.package().CliRoutes(bd, hive_dir)
        result = routes.comment_add_authored(bead, text, author="bh", actor="bh")
        if result.returncode != 0:
            raise RuntimeError(bd.err_line(result))

    return post
