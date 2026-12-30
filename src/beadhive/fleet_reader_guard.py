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

A value can be the new thing too: a key that already exists with an older value
(``hq.admission_policy`` was ``manual`` only until 0.45.0) is rejected by older readers once it
carries a widened value. :data:`VALUE_MIN_READER` records those floors; a publish that sets
such a value over a different existing one is refused like a new key and meets the same switch
freeze.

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
    # The high-value name list of the worktree retention scan (bh-a5kqf7; absent from the
    # v0.54.13 config schema).
    "work.precious_names": "0.54.14",
    # Keys of the 0.45.0 cycle (absent from the v0.44.4 config schema; the next release is 0.45.0,
    # the first with the host-runtime contract, docs/HOST-RUNTIME.md).
    "hq.trust_profile": "0.45.0",
    "hq.placement_mode": "0.45.0",
    "hq.tenure": "0.45.0",
    "hq.tenure_cache": "0.45.0",
    "hq.tenure_refresh": "0.45.0",
    # ``managed_repos[].project_id`` (bh-m2irb), written by ``registry.register`` under
    # ``hive.adopt_existing``; reached as ``hives.<id>.project_id``.
    "project_id": "0.45.0",
    # The whole ``hive`` section is new: write_policy, sync.*, adopt_existing, readiness_*.
    "hive": "0.45.0",
    # Keys of the 0.46.0 cycle (absent from the v0.45.0 config schema; the multi-writer open mode
    # epic bh-vx6qni ships in 0.46.0). ``work.integration`` covers ``mode`` (bh-ktyvw6) and
    # ``max_retries`` (bh-4nozqp).
    "work.integration": "0.46.0",
    # Keys of the 0.48.0 cycle (absent from the v0.47.0 config schema): the opt-in advisory
    # remote-validation section (bh-ggzzgt.3).
    "work.validation_remote": "0.48.0",
    # Keys of the 0.49.0 cycle (absent from the v0.48.0 config schema): remote-validation
    # routing and its global-only trust section (bh-nr83ti; routing ADR D1, trust ADR section 8).
    "work.validation_routing": "0.49.0",
    "work.validation_trust": "0.49.0",
    # Keys of the 0.50.0 cycle (absent from the v0.49.0 config schema): the configurable
    # validate-ref base (bh-am7yv4), on the advisory lane and on each gh-actions routing entry.
    "work.validation_remote.ref_base": "0.50.0",
    "work.validation_routing.backends[].ref_base": "0.50.0",
    # Keys of the 0.54.0 cycle (absent from the v0.53.x config schema): HQ's host-local Beads
    # publish timer (bh-8fdm2h), covering enabled, interval and retry_backoff.
    "hq.sync": "0.54.0",
    "hq.sync.enabled": "0.54.0",
    "hq.sync.interval": "0.54.0",
    "hq.sync.retry_backoff": "0.54.0",
    # Keys of the 0.54.5 cycle (absent from the v0.54.4 config schema): the stateful probe
    # (bh-k4g7z0), covering enabled, manifest and phases.
    "work.gate.stateful_probe": "0.54.5",
    # Keys of the 0.54.6 cycle (absent from the v0.54.5 config schema): the check-phase subset of
    # a key routed remotely at submit (bh-xx29pj), covering enabled and recipe_prefix.
    "work.gate.check_subset": "0.54.6",
    # The per-hive regenerate tier entries (bh-fyfgpg, generated-artifacts ADR A1.7). A list of
    # mappings is walked as ``regenerate[]``, so its entry keys need their own prefix; the bare
    # key covers an empty list and the key itself.
    "work.conflict.regenerate": "0.54.6",
    "work.conflict.regenerate[]": "0.54.6",
    # The remote-red policy of a trust entry (trust ADR Amendment RR, RR.7; bh-u5qrn2). A trust
    # field's dotted path carries the routing entry's name, so it is recorded under the generic
    # entry segment ``*`` that :func:`generic_key` maps every name to.
    "work.validation_trust.*.on_remote_red": "0.54.6",
    "work.validation_trust.*.on_remote_red_keys": "0.54.6",
    # Sharing a verified remote result between gates (trust ADR Amendment PE; bh-fy971z; absent
    # from the v0.54.23 config schema).
    "work.validation_trust.*.share": "0.54.24",
    # The wait bound of the merge of one bead (Amendment PE.4; bh-op1a3u).
    "work.validation_trust.*.merge_wait_seconds": "0.54.24",
    "work.validation_trust.*.predispatch": "0.54.24",
    # Keys of the 0.54.7 cycle (absent from the v0.54.6 config schema).
    # Host-owned memory admission for claim/assign (bh-1v6c71): enabled, floor and tmpfs_max.
    "work.agent_admission": "0.54.7",
    # The post-landing container probe (bh-bqx9k2): enabled, auto_refresh and generated_globs.
    "work.container_probe": "0.54.7",
    # Keys of the 0.54.14 cycle (absent from the v0.54.13 config schema): whether claim may skip
    # its state pull, and how long it may wait for HQ to say so (bh-izfwlg).
    "work.state_pull": "0.54.14",
    "work.state_pull_hq_timeout": "0.54.14",
}

#: Mappings whose next dotted segment is a user-chosen entry name (``work.validation_trust.
#: gh-actions.mode``), so a floor recorded for one of their fields cannot name it literally: the
#: name is read as ``*`` before any lookup (:func:`generic_key`; trust ADR Amendment RR, RR.7).
NAMED_ENTRY_MAPS: tuple[str, ...] = ("work.validation_trust",)

#: First release whose config reader accepts a WIDENED value of an existing fleet key, by dotted key
#: then value (``None`` is the null value). Derived from the config schema: ``git diff v0.44.4
#: HEAD`` of ``config-v1.schema.json`` removes exactly one constraint on an existing key,
#: ``hq.admission_policy`` ``const: manual`` -> ``anyOf[enum [manual, open], null]``
#: (bh-sfp9o.4), so both ``open`` and null are new to older readers; that is the only widening.
#: Add an entry with every value a release widens (``tests/test_fleet_reader_guard.py`` diffs the
#: schema against a pinned v0.44.4 copy and fails when one is missing).
VALUE_MIN_READER: dict[str, dict[str | None, str]] = {
    "hq.admission_policy": {"open": "0.45.0", None: "0.45.0"},
}

#: The same for a NEW MEMBER of an existing LIST value, by dotted key then member: the schema
#: types these as string lists, so only the reader's own validator refuses an unknown member.
LIST_MEMBER_MIN_READER: dict[str, dict[str, str]] = {
    # ``finish`` as a column of a trust entry (trust ADR Amendment PE.4).
    "work.validation_trust.*.accept_at": {"finish": "0.54.24"},
    "work.validation_trust.*.shadow_at": {"finish": "0.54.24"},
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
_UNRECORDED = (
    "an attempt opened and then `current` went back to `from` with no rollback recorded (the "
    "switch did not finish and its record was not repaired). Run `$BH_HOME/launcher/bh-host-launch "
    "reconcile` on that frame to record the rollback"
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
        try:
            return socket.gethostname()
        except OSError:
            return "this host"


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


def generic_key(key: str) -> str:
    """Dotted ``key`` with the entry name under each :data:`NAMED_ENTRY_MAPS` mapping read as
    ``*``: ``work.validation_trust.gh-actions.on_remote_red`` is
    ``work.validation_trust.*.on_remote_red``. Any other key is returned unchanged."""
    for prefix in NAMED_ENTRY_MAPS:
        head = f"{prefix}."
        if key.startswith(head):
            _name, sep, rest = key[len(head) :].partition(".")
            return f"{head}*{sep}{rest}"
    return key


def minimum_for(key: str) -> str | None:
    """The recorded minimum reader release of dotted ``key`` (longest matching prefix), with an
    entry name read as ``*`` first (:func:`generic_key`)."""
    parts = generic_key(key).split(".")
    for end in range(len(parts), 0, -1):
        found = KEY_MIN_READER.get(".".join(parts[:end]))
        if found:
            return found
    return None


def value_minimum_for(key: str, value) -> str | None:
    """The recorded minimum reader of ``value`` for ``key`` (longest matching prefix), if any;
    for a list, the highest floor of its members (:data:`LIST_MEMBER_MIN_READER`)."""
    if isinstance(value, list):
        members = LIST_MEMBER_MIN_READER.get(generic_key(key), {})
        found = [members[item] for item in value if isinstance(item, str) and item in members]
        return max(found, key=_release_order) if found else None
    if value is not None and not isinstance(value, str):
        return None  # a mapping, number or bool: no recorded floor
    parts = generic_key(key).split(".")
    for end in range(len(parts), 0, -1):
        found = VALUE_MIN_READER.get(".".join(parts[:end]), {}).get(value)
        if found:
            return found
    return None


def _release_order(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _has_value_floor(key: str) -> bool:
    parts = generic_key(key).split(".")
    return any(".".join(parts[:end]) in VALUE_MIN_READER for end in range(len(parts), 0, -1))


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
    elif found.row == host_runtime_reader.UNRECORDED_ROLLBACK:
        advice = _UNRECORDED
    elif found.row == host_runtime_reader.ABORTED:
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
    """``(refusal, warnings)`` for publishing a new fleet key (or a value-floored value) while
    ``found`` switches are open."""
    found = list(found)
    if not found or mode(environ) == "off":
        return None, []
    named = "; ".join(f"{s.frame}: {s.state} {s.detail}. {s.advice}" for s in found)
    message = (
        "a new fleet key or widened value is frozen while a frame's release switch is "
        f"unconfirmed ({named}). "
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
    minimum: str | None = None,
    what: str | None = None,
) -> Verdict:
    """Whether publishing NEW fleet key ``key`` (or, with ``minimum`` and ``what``, a widened
    value of it) is safe for every live reader."""
    from .process_versions import installed_version, older

    chosen = mode(environ)
    if chosen == "off":
        return Verdict(None, ())
    publisher = publisher or installed_version()
    found = list(readers()) if readers is not None else [*local_readers(), *fleet_readers()]
    minimum = minimum or minimum_for(key)
    what = what or key
    reference = minimum or publisher
    behind = [(name, version) for name, version in found if older(version, reference)]
    if not behind:
        return Verdict(None, ())
    named = ", ".join(f"{name} on {version}" for name, version in behind)
    if minimum is None:
        return Verdict(
            None,
            (
                f"{what} is new to the fleet document and these readers run a release older than "
                f"this CLI ({publisher}): {named}; if the key is newer than they are they will "
                "reject the document. Upgrade or restart them first.",
            ),
        )
    message = (
        f"{what} needs readers on {minimum} or newer; {named} would reject the fleet document. "
        "Upgrade or restart them first"
    )
    if chosen == "warn":
        return Verdict(None, (f"{message} ({MODE_ENV}=warn: publishing anyway)",))
    return Verdict(f"{message}, or set {MODE_ENV}=warn to publish anyway", ())


def _leaves(dotted: str, value) -> list[tuple[str, object]]:
    """``(dotted, value)`` and, for a mapping value, every leaf under it. A list is walked entry
    by entry (``managed_repos[].project_id``) when its entries are mappings, so a key inside a
    list entry is seen too."""
    leaves: list[tuple[str, object]] = []
    if isinstance(value, Mapping) and value:
        for name, child in value.items():
            leaves.extend(_leaves(f"{dotted}.{name}", child))
        return leaves
    if isinstance(value, list) and any(isinstance(item, Mapping) and item for item in value):
        for item in value:
            leaves.extend(_leaves(f"{dotted}[]", item))
        return leaves
    return [(dotted, value)]


def _schema_key(dotted: str) -> str:
    """A per-hive override ``hives.<id>.<key>``, or a ``managed_repos[].<key>`` entry key, is read
    as ``<key>``; an entry name under a :data:`NAMED_ENTRY_MAPS` mapping is read as ``*``."""
    head, sep, tail = dotted.partition("[].")
    if sep and "." not in head:
        return generic_key(tail)
    parts = dotted.split(".")
    return generic_key(".".join(parts[2:]) if len(parts) > 2 and parts[0] == "hives" else dotted)


def preflight(
    dotted: str,
    value,
    *,
    exists: Callable[[str], bool] = lambda _key: False,
    current: Callable[[str], object] | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str | None, list[str]]:
    """``(refusal, warnings)`` for publishing ``dotted`` = ``value`` (``bh config set --scope
    fleet``). Every leaf the write introduces is checked, a mapping value leaf by leaf, so
    setting a parent that already exists cannot carry a new key past the guard; a leaf
    ``exists`` reports already in the fleet document is skipped, unless its value has a floor in
    :data:`VALUE_MIN_READER` and ``current`` (the document's value for a leaf) differs from the
    written one: a widened value is checked like a new key. Readers are read once."""
    if mode(environ) == "off":
        return None, []
    new: list[
        tuple[str, object, str | None]
    ] = []  # (key, value-floor minimum or None for a new key)
    for key, leaf in _leaves(dotted, value):
        floor = value_minimum_for(_schema_key(key), leaf)
        if "[]" in key:
            # A list entry key has no dotted address, so it is never "already present"; only a
            # key or value with a recorded floor is checked (an ordinary entry key is not new).
            if floor is not None or minimum_for(_schema_key(key)) is not None:
                new.append((key, leaf, floor))
        elif not exists(key):
            # A key with value floors has existed for older readers (``hq.admission_policy``
            # since 0.21.0): only its floored values are new to them.
            if floor is not None or not _has_value_floor(_schema_key(key)):
                new.append((key, leaf, floor))
        elif floor is not None and (current is None or current(key) != leaf):
            new.append((key, leaf, floor))
    if not new:
        return None, []
    refusal, warnings = switch_refusal(switches(), environ=environ)
    if refusal is not None:
        return refusal, warnings
    listed = [*local_readers(), *fleet_readers()]
    for key, leaf, floor in new:
        verdict = check(
            _schema_key(key),
            readers=lambda: listed,
            environ=environ,
            minimum=floor,
            what=f"{_schema_key(key)}: {'null' if leaf is None else leaf}" if floor else None,
        )
        warnings.extend(verdict.warnings)
        if verdict.refusal is not None:
            return verdict.refusal, warnings
    return None, warnings


def guard_new_project_id(cfg, provider: str, org: str, repo: str, prefix: str, project_id: str):
    """Refuse (or warn about) registering a NEW ``managed_repos[].project_id`` into the fleet
    document while a reader below its floor would reject it. ``registry.register`` writes the key
    (it cannot import this module: registry sits in a cycle with it), so ``bh hive add`` and
    ``bh hive onboard`` call this first. Raises ``typer.Exit(1)`` on a refusal."""
    import typer

    from . import registry

    if not project_id or registry.registry_scope() != "fleet":
        return
    prior = registry.find_entry(cfg, provider, org, repo)
    if prior is not None and prior.get("project_id"):
        return
    refusal, warnings = preflight(f"hives.{prefix}.project_id", project_id)
    for warning in warnings:
        typer.echo(f"\u26a0 {warning}", err=True)
    if refusal is not None:
        typer.echo(f"\u2717 {refusal}", err=True)
        raise typer.Exit(1)
