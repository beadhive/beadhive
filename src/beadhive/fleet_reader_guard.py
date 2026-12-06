"""Reader-version preflight for publishing a NEW fleet config key (bh-3n5p1h).

Every config section forbids unknown keys, so a reader on a release older than the one that
introduced a key rejects the whole fleet document carrying it (xeno-mac 2026-12: launchd agents
on 0.42.5 rejected ``work.state_push`` with ``schema_anyOf`` and failed conformance). The
publisher's ``bh --version`` says nothing about those readers. This guard reads the versions of
the processes that actually read the document:

* this host's live bh processes and installed units (:mod:`beadhive.process_versions`);
* every fleet frame's attested release, from the evidence its own beat, session renewal or
  conformance job published (:func:`beadhive.local_only_rollout.measured_frames`, the reader
  evidence ``release-policy`` already reads, bh-lc2rv).

A second rule (host runtime ADR Decision 12) refuses a new key while **any** frame's release
switch is ``pending`` or ``held``: during an unconfirmed switch the frame's beat attests ``to``, so
a key ``from`` cannot read could be published mid-gate and break the rollback. See
:func:`switch_refusal`.

A key listed in :data:`KEY_MIN_READER` has a known minimum: a reader below it is refused (or only
warned about, per :data:`MODE_ENV`). A key not listed has no recorded minimum, so a reader older
than the publishing CLI is a warning, never a refusal. A reader whose version is unknown (an
older process that publishes no version, an unreadable authority) is never a refusal.

The mode is a per-host environment knob, deliberately not a config key: a new key is the very
thing a stale reader rejects.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import host_runtime_reader

#: ``refuse`` (default) | ``warn`` | ``off``.
MODE_ENV = "BH_FLEET_READER_GUARD"
MODES = ("refuse", "warn", "off")

#: First release whose config reader accepts each fleet key (a dotted prefix). Add an entry with
#: every new fleet key; ``managed_repos[].local_only`` has its own floor (``local_only_rollout``).
KEY_MIN_READER: dict[str, str] = {
    "work.state_push": "0.42.6",
    # Keys of the 0.45.0 cycle (absent from the v0.44.4 config schema; the next release is 0.45.0,
    # the first with the host-runtime contract, docs/HOST-RUNTIME.md).
    "hq.trust_profile": "0.45.0",
    # The key exists since 0.21.0 but only as ``manual``; ``open`` (bh-sfp9o.4) is 0.45.0.
    "hq.admission_policy": "0.45.0",
    "hq.placement_mode": "0.45.0",
    "hq.tenure": "0.45.0",
    "hq.tenure_cache": "0.45.0",
    "hq.tenure_refresh": "0.45.0",
    # The whole ``hive`` section is new: write_policy, sync.*, adopt_existing, readiness_*.
    "hive": "0.45.0",
}

Reader = tuple[str, str | None]


@dataclass(frozen=True)
class Verdict:
    refusal: str | None
    warnings: tuple[str, ...]


_EXITS = (
    "the frame attests the new release, so a key its previous release cannot read would break "
    "the rollback. Finish the switch on that frame with `bh host runtime confirm` or "
    "`bh host runtime rollback`"
)
_REPAIR = (
    "`current` is still `from` and no attempt opened, so the switch never ran and its record "
    "was not repaired (no launcher answered). Run `$BH_HOME/launcher/bh-host-launch reconcile` "
    "on that frame to record it as aborted"
)
_INCONSISTENT = (
    "`current` names neither release, so someone moved it by hand. Point `current` back by "
    "hand, then `bh host runtime confirm` or `bh host runtime rollback`"
)


def _label() -> str:
    """This frame's id when the host is enrolled as one, else the hostname."""
    import socket

    try:
        from . import host

        return host.enrolled_frame_id() or socket.gethostname()
    except Exception:  # noqa: BLE001
        return socket.gethostname()


@dataclass(frozen=True)
class Switch:
    """One frame's unconfirmed (or unreadable) release switch."""

    frame: str
    state: str  # ``pending`` | ``held`` | ``unreadable``
    detail: str  # ``from -> to`` and any reason, or why it is unreadable
    #: Row-specific recovery; the default is the in-progress exit pair.
    advice: str = _EXITS


def mode(environ: Mapping[str, str] | None = None) -> str:
    environ = os.environ if environ is None else environ
    value = (environ.get(MODE_ENV) or "refuse").strip().lower()
    return value if value in MODES else "refuse"


def minimum_for(key: str) -> str | None:
    """The recorded minimum reader release of dotted ``key`` (longest matching prefix)."""
    parts = key.split(".")
    for end in range(len(parts), 0, -1):
        found = KEY_MIN_READER.get(".".join(parts[:end]))
        if found:
            return found
    return None


def fleet_readers() -> list[Reader]:
    """``(frame, attested release)`` for every fleet frame; unknown when unreadable."""
    from .frame_release_policy import attested_release
    from .local_only_rollout import measured_frames

    try:
        measured = measured_frames()
    except Exception:  # noqa: BLE001 — an unreadable authority is unknown, never a refusal
        return [("fleet frames", None)]
    if measured is None:
        return []
    state, evidence = measured
    readers: list[Reader] = []
    for frame, entry in sorted((state.get("frames") or {}).items()):
        for slot in ("active", "candidate"):
            record = (entry or {}).get(slot)
            if record is None:
                continue
            readers.append(
                (f"frame {frame} ({slot})", attested_release(record, evidence.get((frame, slot))))
            )
    return readers


def local_readers() -> list[Reader]:
    from . import process_versions

    try:
        return process_versions.live_reader_versions()
    except Exception:  # noqa: BLE001 — unreadable local state names no reader
        return []


def local_switches(
    home: Path | None = None, *, runner: host_runtime_reader.Runner | None = None
) -> list[Switch]:
    """This host's switch, read through the reconcile rule
    (:func:`beadhive.host_runtime_reader.read`; Python never writes switch state). Only an
    unconfirmed (``pending`` / ``held``) or unreadable record is returned; ``confirmed``,
    ``rolled-back`` and ``aborted`` (a ``rolled-back`` record) are settled."""
    try:
        home = home or host_runtime_reader.default_home()
        if not (home / "switch.json").exists() and not (home / "switch.json").is_symlink():
            return []
        kwargs = {} if runner is None else {"runner": runner}
        found = host_runtime_reader.read(home, **kwargs).classification
    except Exception as exc:  # noqa: BLE001 — an unreadable state fails closed, like the freeze
        return [
            Switch(
                _label(), "unreadable", f"the switch state could not be read: {exc}", _unreadable()
            )
        ]
    if not found.frozen:
        return []
    rec = found.record
    if rec is None:
        return [
            Switch(
                _label(),
                "unreadable",
                found.detail or "switch.json is unreadable",
                _unreadable(),
            )
        ]
    why = f" ({rec.reason})" if rec.reason else ""
    if found.row == host_runtime_reader.INCONSISTENT:
        advice = _INCONSISTENT
    elif found.row in (host_runtime_reader.ABORTED, host_runtime_reader.UNRECORDED_ROLLBACK):
        advice = _REPAIR
    else:
        advice = _EXITS
    return [Switch(_label(), rec.state, f"{rec.from_version} -> {rec.to_version}{why}", advice)]


def _unreadable() -> str:
    from .host_runtime_freeze import _UNREADABLE

    return f"switch.json is unreadable, which counts as unconfirmed. Recovery: {_UNREADABLE}"


def rollout_switches() -> list[Switch]:
    """Other frames' switches from their rollout reports (Decision 7).

    The rollout record is served by hq-service and has no Python reader yet, so no other frame is
    seen until it lands; a manual switch on another host is never seen (Decision 12)."""
    return []


def switches() -> list[Switch]:
    return [*local_switches(), *rollout_switches()]


def switch_refusal(found: Iterable[Switch], *, environ: Mapping[str, str] | None = None):
    """``(refusal, warnings)`` for publishing a new fleet key while ``found`` switches are open."""
    found = list(found)
    if not found or mode(environ) == "off":
        return None, []
    named = "; ".join(f"{s.frame}: {s.state} {s.detail}. {s.advice}" for s in found)
    message = (
        f"a new fleet key is frozen while a frame's release switch is unconfirmed ({named}). "
        "One held frame freezes new-key publishing fleet-wide"
    )
    if mode(environ) == "warn":
        return None, [f"{message} ({MODE_ENV}=warn: publishing anyway)"]
    return f"{message}, or set {MODE_ENV}=warn to publish anyway", []


def check(
    key: str,
    *,
    publisher: str | None = None,
    readers: Callable[[], Iterable[Reader]] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Verdict:
    """Whether publishing NEW fleet key ``key`` is safe for every live reader."""
    from .process_versions import installed_version, older

    chosen = mode(environ)
    if chosen == "off":
        return Verdict(None, ())
    publisher = publisher or installed_version()
    found = list(readers()) if readers is not None else [*local_readers(), *fleet_readers()]
    minimum = minimum_for(key)
    reference = minimum or publisher
    behind = [(name, version) for name, version in found if older(version, reference)]
    if not behind:
        return Verdict(None, ())
    named = ", ".join(f"{name} on {version}" for name, version in behind)
    if minimum is None:
        return Verdict(
            None,
            (
                f"{key} is new to the fleet document and these readers run a release older than "
                f"this CLI ({publisher}): {named}; if the key is newer than they are they will "
                "reject the document. Upgrade or restart them first.",
            ),
        )
    message = (
        f"{key} needs readers on {minimum} or newer; {named} would reject the fleet document. "
        "Upgrade or restart them first"
    )
    if chosen == "warn":
        return Verdict(None, (f"{message} ({MODE_ENV}=warn: publishing anyway)",))
    return Verdict(f"{message}, or set {MODE_ENV}=warn to publish anyway", ())


def _new_leaves(dotted: str, value) -> list[str]:
    """``dotted`` and, for a mapping value, every leaf under it: all new to the document."""
    if not isinstance(value, Mapping) or not value:
        return [dotted]
    leaves = []
    for name, child in value.items():
        leaves.extend(_new_leaves(f"{dotted}.{name}", child))
    return leaves


def _schema_key(dotted: str) -> str:
    """A per-hive override ``hives.<id>.<key>`` is read as ``<key>``."""
    parts = dotted.split(".")
    return ".".join(parts[2:]) if len(parts) > 2 and parts[0] == "hives" else dotted


def preflight(
    dotted: str,
    value,
    *,
    exists: Callable[[str], bool] = lambda _key: False,
    environ: Mapping[str, str] | None = None,
) -> tuple[str | None, list[str]]:
    """``(refusal, warnings)`` for publishing ``dotted`` = ``value`` (``bh config set --scope
    fleet``). Every leaf the write introduces is checked, a mapping value leaf by leaf, so
    setting a parent that already exists cannot carry a new key past the guard; a leaf
    ``exists`` reports already in the fleet document is skipped. Readers are read once."""
    if mode(environ) == "off":
        return None, []
    new = [key for key in _new_leaves(dotted, value) if not exists(key)]
    if not new:
        return None, []
    refusal, warnings = switch_refusal(switches(), environ=environ)
    if refusal is not None:
        return refusal, warnings
    listed = [*local_readers(), *fleet_readers()]
    for key in new:
        verdict = check(_schema_key(key), readers=lambda: listed, environ=environ)
        warnings.extend(verdict.warnings)
        if verdict.refusal is not None:
            return verdict.refusal, warnings
    return None, warnings
