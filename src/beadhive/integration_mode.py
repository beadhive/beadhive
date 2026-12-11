"""``work.integration.mode``: who executes and publishes a hive's git integration (bh-ktyvw6).

Trust-profiles ADR, "Amendment 2026-12-05: shared integration for open hives" (epic
``bh-vx6qni``). Per hive, one of:

* ``local`` (the default) — today's behaviour: under the ``open`` write policy a frame that is
  not the hive's writer holds {``author``, ``claim``} (:data:`beadhive.guard.OPEN_CAPABILITIES`);
  ``execute`` and ``publish`` stay with the writer.
* ``shared`` — under an effective ``open`` write policy the non-writer set grows to
  {``author``, ``claim``, ``execute``, ``publish``}. ``publish`` off the writer covers only the
  git verbs (:data:`SHARED_PUBLISH_VERBS`: ``work submit``, ``work merge``, ``work finish``),
  asked explicitly through :func:`beadhive.guard.guard_capability`; any other ``publish`` ask —
  a store publish, the intake lock's primary check (so a merge off the writer drafts no merge
  milestone) — stays with the writer. Only a lease held by another frame is waived; a hive with
  no lease at all (or a released one) still refuses, cut-over or lease-gated (a legacy host with
  no cached lease at all keeps the single-host default and is admitted as today). ``push_state``
  still publishes only to ``refs/dolt/frame/<id>`` and the in-data fence on Dolt ``main`` is
  untouched: this module widens the guard's decision, nothing else.
  Every such command prints the readiness warning naming the accepted merge risk once and
  counts the event (:func:`beadhive.write_policy.readiness`).

Under any write policy other than ``open``, ``shared`` is **inert**: it changes no decision,
and ``bh doctor`` and ``bh hq why <hive>`` say so.

**Resolution** (:func:`resolve`), mirroring ``hive.write_policy``
(:func:`beadhive.write_policy.resolve`). The default is ``local``. Then, in order:

1. the fleet layer — the hive's own ``managed_repos[].work.integration.mode``, else the fleet
   default ``work.integration.mode``. It is honoured as signed when the fleet runs ``trusted``
   authority; otherwise it may only tighten (``shared`` -> ``local``);
2. the host override — ``work.integration.mode`` in this host's ``host.yaml``, which may only
   tighten the result of step 1.

``local`` requires more trust than ``shared`` (fewer frames move the integration branch). A layer
whose value is invalid or would loosen is refused and reported; the mode keeps its value.

This module decides and reports; it runs nothing. The guard and the reporting surfaces resolve
it by name, so it stays outside their import cycle.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from dataclasses import dataclass

LOCAL = "local"
SHARED = "shared"
MODES: tuple[str, ...] = (LOCAL, SHARED)
DEFAULT = LOCAL

#: More trust required of the environment = higher rank.
MODE_RANK: dict[str, int] = {SHARED: 0, LOCAL: 1}

#: The capabilities ``shared`` adds to a non-writer's set under ``open``.
SHARED_CAPABILITIES = frozenset({"execute", "publish"})
#: The only verbs ``publish`` covers off the writer under ``shared`` (the git verbs).
SHARED_PUBLISH_VERBS: tuple[str, ...] = ("work submit", "work merge", "work finish")

#: The dotted key, for messages.
KEY = "work.integration.mode"
#: The knob name an override outcome carries.
KNOB = "integration_mode"

#: The merge risk the operator accepted by opting in (amendment, "The risk the operator
#: accepted"). Named once per command by the readiness warning.
MERGE_RISK = (
    "several frames integrate the git branch without a primary, so textual and semantic "
    "conflicts, lost push races and double claims can happen; validation, the secret scan "
    "and the lease on the push catch them before they land"
)


@dataclass(frozen=True)
class EffectiveMode:
    """The integration mode one hive runs on this host, and why."""

    name: str = DEFAULT
    #: Where :attr:`name` came from: ``default`` or the override's key and source.
    source: str = "default"
    hive: str = ""
    #: Each layer's outcome (:class:`beadhive.trust_profiles.OverrideOutcome`).
    outcomes: tuple = ()

    @property
    def shared(self) -> bool:
        return self.name == SHARED

    @property
    def refusals(self) -> tuple:
        return tuple(outcome for outcome in self.outcomes if not outcome.accepted)

    def active(self, policy) -> bool:
        """Whether ``shared`` changes decisions here: only under an effective ``open`` policy."""
        return self.shared and policy is not None and bool(policy.open)

    def inert(self, policy) -> bool:
        """``shared`` under any policy other than ``open``: it changes no decision."""
        return self.shared and not self.active(policy)

    def allows(self, capability: str, verb: str = "") -> bool:
        """Whether ``shared`` lets a non-writer exercise `capability` for `verb` (the caller has
        already established the policy is ``open``). ``publish`` covers the git verbs only."""
        if not self.shared or capability not in SHARED_CAPABILITIES:
            return False
        return capability != "publish" or verb in SHARED_PUBLISH_VERBS

    def describe(self, policy=None) -> str:
        """``shared (managed_repos[bh].work.integration.mode (fleet.yaml))`` plus, when it changes
        no decision, why: ``inert: the write policy is forward, not open``."""
        origin = "default" if self.source == "default" else self.source
        text = f"{self.name} ({origin})"
        if policy is not None and self.inert(policy):
            text += f"; inert: the write policy is {policy.name}, not open"
        return text

    def as_dict(self, policy=None) -> dict:
        return {
            "mode": self.name,
            "source": self.source,
            "active": self.active(policy),
            "inert": self.inert(policy),
            "line": self.describe(policy),
            "refused_overrides": [outcome.message for outcome in self.refusals],
        }


def _trust_profiles():
    return importlib.import_module("beadhive.trust_profiles")


def resolve(
    *,
    trusted_authority: bool,
    fleet_default: str | None = None,
    hive_override: str | None = None,
    host_override: str | None = None,
    hive: str = "",
) -> EffectiveMode:
    """The effective mode for one hive from its layers (module docstring). Pure.

    `trusted_authority`: the fleet runs ``trusted`` authority, so its layer is honoured as
    signed; otherwise the fleet layer, like the host override, may only tighten."""
    tp = _trust_profiles()
    layers = []
    if hive_override is not None:
        key = f"managed_repos[{hive or '?'}].{KEY}"
        layers.append(tp.Override(KNOB, key, hive_override, "fleet.yaml", signed=trusted_authority))
    elif fleet_default is not None:
        layers.append(tp.Override(KNOB, KEY, fleet_default, "fleet.yaml", signed=trusted_authority))
    if host_override is not None:
        layers.append(tp.Override(KNOB, KEY, host_override, "host.yaml", signed=False))
    current, source, outcomes = DEFAULT, "default", []
    for layer in layers:
        requested = str(layer.value).strip().lower() if layer.value is not None else ""
        if requested not in MODES:
            outcomes.append(
                tp.OverrideOutcome(
                    layer,
                    "refused",
                    layer.value,
                    f"{layer.key}: {layer.value!r} ({layer.source}) must be one of "
                    f"{', '.join(MODES)} — refused, the mode stays {current}",
                )
            )
            continue
        direction = MODE_RANK[requested] - MODE_RANK[current]
        if direction > 0:
            effect = "tightened"
        elif direction == 0:
            effect = "unchanged"
        elif layer.signed:
            effect = "loosened"
        else:
            why = (
                "a host override may only tighten it"
                if layer.source == "host.yaml"
                else "the fleet layer is honoured as-is only under trusted authority"
            )
            outcomes.append(
                tp.OverrideOutcome(
                    layer,
                    "refused",
                    requested,
                    f"{layer.key}: {requested} ({layer.source}) would loosen the integration mode "
                    f"from {current}; {why} — refused, the mode stays {current}",
                )
            )
            continue
        if effect != "unchanged":
            current, source = requested, f"{layer.key} ({layer.source})"
        outcomes.append(tp.OverrideOutcome(layer, effect, requested))
    return EffectiveMode(name=current, source=source, hive=hive, outcomes=tuple(outcomes))


def _mode_of(settings) -> object:
    work = settings.get("work") if isinstance(settings, Mapping) else None
    integration = work.get("integration") if isinstance(work, Mapping) else None
    return integration.get("mode") if isinstance(integration, Mapping) else None


def layers(entry, cfg, host: Mapping | None = None) -> dict:
    """``{fleet_default, hive_override, host_override}`` for `entry`, read exactly as
    :func:`beadhive.write_policy.layers` reads ``hive.write_policy``: the merged `cfg` carries
    the host value when host.yaml sets it, so the fleet document is read only then."""
    write_policy = importlib.import_module("beadhive.write_policy")
    host = write_policy._host_settings() if host is None else host
    host_value = _mode_of(host)
    fleet_value = _mode_of(cfg) if host_value is None else _mode_of(write_policy._fleet_settings())
    return {
        "fleet_default": fleet_value,
        "hive_override": _mode_of(entry or {}),
        "host_override": host_value,
    }


def for_entry(entry, *, cfg=None, profile=None, host: Mapping | None = None) -> EffectiveMode:
    """The effective mode for a registered hive `entry` on this host. `profile` is the
    :class:`beadhive.trust_profiles.ResolvedProfile` this host runs (read when ``None``)."""
    write_policy = importlib.import_module("beadhive.write_policy")
    cfg = write_policy._config().load() if cfg is None else cfg
    host = write_policy._host_settings() if host is None else host
    profile = write_policy.trust_profile(host) if profile is None else profile
    return resolve(
        trusted_authority=profile.authority_mode == "trusted",
        **layers(entry, cfg, host),
        hive=str((entry or {}).get("prefix") or ""),
    )


def why_note(mode: EffectiveMode, policy) -> str:
    """The sentence ``bh hq why`` appends about the mode: ``""`` for the default ``local``
    with nothing refused."""
    parts = []
    if mode.shared:
        if mode.active(policy):
            parts.append(
                f"{KEY} {mode.describe(policy)}: a non-writer also holds execute and publish "
                f"(publish for {', '.join(SHARED_PUBLISH_VERBS)} only)"
            )
        else:
            parts.append(f"{KEY} {mode.describe(policy)}: it changes no decision")
    parts += [f"refused: {message}" for message in (o.message for o in mode.refusals)]
    return "; ".join(parts)
