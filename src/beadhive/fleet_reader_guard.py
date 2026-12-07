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

#: ``refuse`` (default) | ``warn`` | ``off``.
MODE_ENV = "BH_FLEET_READER_GUARD"
MODES = ("refuse", "warn", "off")

#: First release whose config reader accepts each fleet key (a dotted prefix). Add an entry with
#: every new fleet key; ``managed_repos[].local_only`` has its own floor (``local_only_rollout``).
KEY_MIN_READER: dict[str, str] = {
    # ``work.integration`` (bh-ktyvw6) is absent from the v0.44.4 config schema; it ships in the
    # next release, 0.45.0.
    "work.integration": "0.45.0",
    "work.state_push": "0.42.6",
}

Reader = tuple[str, str | None]


@dataclass(frozen=True)
class Verdict:
    refusal: str | None
    warnings: tuple[str, ...]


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
    listed = [*local_readers(), *fleet_readers()]
    warnings: list[str] = []
    for key in new:
        verdict = check(_schema_key(key), readers=lambda: listed, environ=environ)
        warnings.extend(verdict.warnings)
        if verdict.refusal is not None:
            return verdict.refusal, warnings
    return None, warnings
