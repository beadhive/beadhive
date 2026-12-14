"""Effective-config checks of `work.validation_routing` and `work.validation_trust` (bh-nr83ti).

The single-layer rules are validators on the models in ``..contracts``. What needs more than
one layer, or more than one section, lives here, as pure functions over loaded mappings:

* the routing section is layered per hive over global with the landed rule (a mapping merges
  field by field, a list replaces whole; routing ADR D1), and its ``problems()`` run on that
  effective section;
* the trust section is read from the global layer only; a per-hive value is a refusal, never a
  silent drop (trust ADR section 8; a host-layer value is already refused at load by the
  fleet/host partition, ``partition.FLEET_HOST_OVERRIDE_ALLOWLIST`` holds no trust key);
* per hive, on its effective config: a trust name that matches a routed entry of a different
  ``type`` is refused; a trust name no routed entry carries is inert (a doctor note); and, OD1 =
  A, an ``accept``-mode remote entry routed in a hive whose effective ``work.landing`` is ``pr``
  or whose ``work.validation`` is ``loose`` is inert (a doctor note), never refused.

Messages name the field and the rule and never echo a configured value that could be a secret.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from ..contracts import (
    ValidationRoutingConfig,
    ValidationTrustConfig,
    routing_name_is_safe,
    validation_trust_problems,
)
from .resolution import deep_merge

ROUTING_KEY = "validation_routing"
TRUST_KEY = "validation_trust"
REMOTE_KEY = "validation_remote"

#: Defaults of the two per-hive settings condition 13 reads (``config_work_settings``).
_DEFAULT_LANDING = "local"
_DEFAULT_VALIDATION = "relaxed"


@dataclass(frozen=True, slots=True)
class RoutingFindings:
    """One scope's findings: ``problems`` refuse (errors); ``notes`` are doctor notes only."""

    problems: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def _section(work: Mapping[str, Any] | None, key: str) -> Mapping[str, Any]:
    value = (work or {}).get(key)
    return value if isinstance(value, Mapping) else {}


def _setting(
    global_work: Mapping[str, Any] | None, hive_work: Mapping[str, Any] | None, key: str
) -> Any:
    """Per hive > global, as ``config.layered`` resolves a scalar ``work`` key."""
    if hive_work and key in hive_work:
        return hive_work[key]
    return (global_work or {}).get(key)


def host_turns_routing_off(host_work: Mapping[str, Any] | None) -> bool:
    """Whether this host's own layer (host.yaml ``work``) sets `work.validation_routing.enabled`
    to ``false``: the one-way off switch of routing ADR D1 (failure row 26)."""
    return _section(host_work, ROUTING_KEY).get("enabled") is False


def effective_routing(
    global_work: Mapping[str, Any] | None,
    hive_work: Mapping[str, Any] | None = None,
    *,
    host_work: Mapping[str, Any] | None = None,
) -> ValidationRoutingConfig:
    """The hive's effective `work.validation_routing`: its own section merged over the global
    one, mappings field by field and ``backends`` whole (routing ADR D1); then, when this host's
    own ``work`` layer (``host_work``) sets ``enabled: false``, routing is off whatever the
    hive or global layer says. A host can only switch routing off, never on: ``enabled: true``
    in ``host_work`` changes nothing (the partition refuses it at load). Raises the model's
    ``ValidationError`` when the merged section is invalid."""
    merged = deep_merge(_section(global_work, ROUTING_KEY), _section(hive_work, ROUTING_KEY))
    if host_turns_routing_off(host_work):
        merged["enabled"] = False
    return ValidationRoutingConfig.model_validate(merged)


def global_trust(global_work: Mapping[str, Any] | None) -> dict[str, ValidationTrustConfig]:
    """The `work.validation_trust` entries of the GLOBAL layer, the only layer trust is read
    from (trust ADR section 8). Raises ``ValidationError`` on an invalid entry, and
    ``ValueError`` (naming no entry) when an entry name is credential-shaped or breaks the name
    rule: schema validation reports that name without echoing it, so no finding here may."""
    section = _section(global_work, TRUST_KEY)
    if not all(routing_name_is_safe(name) for name in section):
        raise ValueError(
            "work.validation_trust has an invalid entry name (reported by schema validation)"
        )
    return {
        str(name): ValidationTrustConfig.model_validate(entry) for name, entry in section.items()
    }


def trust_layer_problems(hive_work: Mapping[str, Any] | None) -> list[str]:
    """A refusal when a per-hive `work` section sets `work.validation_trust` at all.

    Trust is fleet-level and operator-approved: a hive narrows it by leaving the entry out of
    its own routing ``backends``, never with a trust value of its own."""
    if not hive_work or TRUST_KEY not in hive_work:
        return []
    return [
        "work.validation_trust is set in a per-hive layer: trust is read from the global layer "
        "only, and a hive or host value is refused, never merged (trust ADR section 8). Remove "
        "it from this hive; to narrow trust here, leave the entry out of this hive's "
        "work.validation_routing.backends"
    ]


def trust_type_problems(
    routing: ValidationRoutingConfig, trust: Mapping[str, ValidationTrustConfig]
) -> list[str]:
    """Refusals for each trust name that matches a routed entry of a different ``type``: a
    retyped backend is re-approved, never inherited (trust ADR section 8; routing ADR D3)."""
    if not routing.enabled:
        return []
    found = []
    for entry in routing.backends:
        rule = trust.get(entry.name)
        if rule is not None and rule.type != entry.type:
            found.append(
                f"work.validation_trust.{entry.name}.type is {rule.type!r} but this hive routes "
                f"{entry.name!r} as type {entry.type!r}: a trust entry must carry the routed "
                "entry's type (a retyped backend must be re-approved, trust ADR section 8)"
            )
    return found


def inert_trust_notes(
    routing: ValidationRoutingConfig,
    trust: Mapping[str, ValidationTrustConfig],
    *,
    landing: str = _DEFAULT_LANDING,
    validation: str = _DEFAULT_VALIDATION,
) -> list[str]:
    """The doctor notes for trust entries that are inert in this hive (nothing is refused).

    * A trust name no routing entry of the hive carries is never consulted there.
    * OD1 = A: in a hive whose effective ``work.landing`` is ``pr`` or ``work.validation`` is
      ``loose``, no remote verdict counts (trust ADR condition 13), so each ``accept``-mode
      remote entry the hive routes is inert there.

    A hive with routing off routes nothing, so it has no notes."""
    if not routing.enabled:
        return []
    return _unrouted_notes(routing, trust) + _condition_13_notes(
        routing, trust, landing=landing, validation=validation
    )


def _unrouted_notes(
    routing: ValidationRoutingConfig, trust: Mapping[str, ValidationTrustConfig]
) -> list[str]:
    routed = {entry.name for entry in routing.backends}
    return [
        f"work.validation_trust.{name} is inert here: no work.validation_routing entry of this "
        "hive is named so, so it is never consulted (trust ADR section 8)"
        for name in sorted(trust)
        if name not in routed and routing_name_is_safe(name)
    ]


def _condition_13_notes(
    routing: ValidationRoutingConfig,
    trust: Mapping[str, ValidationTrustConfig],
    *,
    landing: str,
    validation: str,
) -> list[str]:
    reasons = [
        reason
        for reason, applies in (
            ("its effective work.landing is pr", landing == "pr"),
            ("its effective work.validation is loose", validation == "loose"),
        )
        if applies
    ]
    if not reasons:
        return []
    accepting = [
        entry.name
        for entry in routing.enabled_backends()
        if entry.is_remote
        and (rule := trust.get(entry.name)) is not None
        and rule.type == entry.type
        and rule.mode == "accept"
    ]
    return [
        f"work.validation_trust.{name} (mode accept) is inert here: {' and '.join(reasons)}, so "
        "no remote verdict counts in this hive and every gate key runs on a local entry (trust "
        "ADR condition 13; operator decision OD1 = A: inert, not refused)"
        for name in accepting
    ]


def check_scope(
    global_work: Mapping[str, Any] | None,
    hive_work: Mapping[str, Any] | None = None,
    *,
    host_work: Mapping[str, Any] | None = None,
    catalog: Collection[str] | None = None,
) -> RoutingFindings:
    """Every routing and trust finding for one scope: the global section alone
    (``hive_work`` None) or one hive's effective config (global trust plus that hive's
    effective routing and ``work`` settings). ``host_work`` is this host's own ``work`` layer,
    read for its one-way ``validation_routing.enabled: false`` (see :func:`effective_routing`).
    ``catalog`` is the scope's attest key names (None skips the catalog check).

    A section that does not validate is reported by schema validation, not here, so its
    findings are skipped rather than guessed. That includes a trust section with a
    credential-shaped or rule-breaking entry name: trust is then None, so no finding formats
    the name. One bad name suppresses the findings of every valid entry beside it too; that
    loses nothing, because the bad name is already a schema error that rejects the config
    (printed as ``<name>``), and the valid entries' findings return once it is fixed."""
    from pydantic import ValidationError

    problems = trust_layer_problems(hive_work)
    try:
        trust = global_trust(global_work)
    except ValueError:  # a pydantic ValidationError is a ValueError too
        trust = None
    if trust is not None and hive_work is None:
        problems.extend(validation_trust_problems(trust))
    try:
        routing = effective_routing(global_work, hive_work, host_work=host_work)
    except ValidationError:
        return RoutingFindings(problems=tuple(problems))
    remote = deep_merge(_section(global_work, REMOTE_KEY), _section(hive_work, REMOTE_KEY))
    problems.extend(
        routing.problems(validation_remote_enabled=remote.get("enabled") is True, catalog=catalog)
    )
    notes: list[str] = []
    if trust is not None:
        problems.extend(trust_type_problems(routing, trust))
        notes = inert_trust_notes(
            routing,
            trust,
            landing=str(_setting(global_work, hive_work, "landing") or _DEFAULT_LANDING),
            validation=str(_setting(global_work, hive_work, "validation") or _DEFAULT_VALIDATION),
        )
    return RoutingFindings(problems=tuple(problems), notes=tuple(notes))


def runner_labels(workflow_text: str) -> set[str]:
    """Every ``runs-on`` label the workflow's jobs pin (a string or a list), for the
    gh-actions ``runner_labels`` check (``GhActionsRoutingBackend.runner_label_problems``).
    Expressions (``${{ ... }}``) are not labels and are skipped."""
    from ruamel.yaml import YAML

    document = YAML(typ="safe").load(workflow_text) or {}
    jobs = document.get("jobs") if isinstance(document, Mapping) else None
    labels: set[str] = set()
    for job in (jobs or {}).values():
        runs_on = job.get("runs-on") if isinstance(job, Mapping) else None
        values = runs_on if isinstance(runs_on, list) else [runs_on]
        labels.update(value for value in values if isinstance(value, str) and "${{" not in value)
    return labels


__all__ = (
    "RoutingFindings",
    "check_scope",
    "effective_routing",
    "global_trust",
    "host_turns_routing_off",
    "inert_trust_notes",
    "runner_labels",
    "trust_layer_problems",
    "trust_type_problems",
)
