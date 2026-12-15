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
    GhActionsRoutingBackend,
    RemoteValidationConfig,
    ValidationRoutingConfig,
    ValidationTrustConfig,
    ref_namespace_problems,
    routing_name_is_safe,
    validation_trust_problems,
)
from .resolution import deep_merge

ROUTING_KEY = "validation_routing"
TRUST_KEY = "validation_trust"
REMOTE_KEY = "validation_remote"

#: The phase-1 workflow the ``work.validation_remote`` lane's pushes start (``validate.yml``).
PHASE1_WORKFLOW = ".github/workflows/validate.yml"

#: Defaults of the two per-hive settings condition 13 reads (``config_work_settings``).
_DEFAULT_LANDING = "local"
_DEFAULT_VALIDATION = "relaxed"
#: The ``work.integration_branch`` default (``config_work_settings.integration_branch``).
_DEFAULT_INTEGRATION = "main"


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


def _integration_mode(
    global_work: Mapping[str, Any] | None, hive_work: Mapping[str, Any] | None
) -> str:
    """The effective ``work.integration.mode`` (per hive > global, key by key; ``local``)."""
    mode = "local"
    for layer in (global_work, hive_work):
        section = (layer or {}).get("integration")
        if isinstance(section, Mapping) and isinstance(section.get("mode"), str):
            mode = section["mode"]
    return mode


def inert_trust_notes(
    routing: ValidationRoutingConfig,
    trust: Mapping[str, ValidationTrustConfig],
    *,
    landing: str = _DEFAULT_LANDING,
    validation: str = _DEFAULT_VALIDATION,
    integration: str = "local",
) -> list[str]:
    """The doctor notes for trust entries that are inert in this hive (nothing is refused).

    * A trust name no routing entry of the hive carries is never consulted there.
    * OD1 = A: in a hive whose effective ``work.landing`` is ``pr`` or ``work.validation`` is
      ``loose``, no remote verdict counts (trust ADR condition 13), so each ``accept``-mode
      remote entry the hive routes is inert there.

    * F5 (trust ADR Amendment S1B): ``finish-exact`` in ``shadow_at`` or ``accept_at`` never
      builds a candidate in a hive whose land is not local, whose ``work.validation`` is not
      ``relaxed``, or whose integration mode is ``shared``.  This note does not need routing on:
      the finish reads the global trust entry whatever the hive routes.

    A hive with routing off routes nothing, so it has no routing notes."""
    notes = _finish_exact_notes(
        trust, landing=landing, validation=validation, integration=integration
    ) + _release_exact_notes(
        routing, trust, landing=landing, validation=validation, integration=integration
    )
    if not routing.enabled:
        return notes
    return (
        _unrouted_notes(routing, trust)
        + _condition_13_notes(routing, trust, landing=landing, validation=validation)
        + notes
    )


def _finish_exact_notes(
    trust: Mapping[str, ValidationTrustConfig], *, landing: str, validation: str, integration: str
) -> list[str]:
    """The F5 notes: a trust entry listing ``finish-exact`` that this hive can never use."""
    reasons = [
        reason
        for reason, applies in (
            (f"its effective work.landing is {landing!r}, not 'local'", landing != "local"),
            (
                f"its effective work.validation is {validation!r}, not 'relaxed'",
                validation != "relaxed",
            ),
            (
                "its work.integration.mode is shared (a shared land whenever the write policy "
                "is open)",
                integration == "shared",
            ),
        )
        if applies
    ]
    if not reasons:
        return []
    return [
        f"work.validation_trust.{name} lists finish-exact and is inert here: "
        f"{' and '.join(reasons)}, so `work finish` builds no candidate and lands as today "
        "(trust ADR Amendment S1B, F5; inert, not refused)"
        for name in sorted(trust)
        if "finish-exact" in (*trust[name].shadow_at, *trust[name].accept_at)
    ]


def _release_exact_notes(
    routing: ValidationRoutingConfig,
    trust: Mapping[str, ValidationTrustConfig],
    *,
    landing: str,
    validation: str,
    integration: str,
) -> list[str]:
    """The RX notes (trust ADR Amendment RX, R5 and RX.1): a trust entry listing
    ``release-exact`` that this hive can never use.  R5 is F5's rule (the same three reasons),
    and the cell exists only for a routed ``gh-actions`` entry with ``dispatch:
    main-with-input``: any other routed entry is advisory at that column.  A hive whose trust
    names ``release-exact`` nowhere gets no note."""
    listed = sorted(
        name
        for name in trust
        if "release-exact" in (*trust[name].shadow_at, *trust[name].accept_at)
    )
    if not listed:
        return []
    reasons = [
        reason
        for reason, applies in (
            (f"its effective work.landing is {landing!r}, not 'local'", landing != "local"),
            (
                f"its effective work.validation is {validation!r}, not 'relaxed'",
                validation != "relaxed",
            ),
            (
                "its work.integration.mode is shared (a shared land whenever the write policy "
                "is open)",
                integration == "shared",
            ),
        )
        if applies
    ]
    routed = {entry.name: entry for entry in routing.backends} if routing.enabled else {}
    found = []
    for name in listed:
        why = list(reasons)
        entry = routed.get(name)
        if entry is not None and (entry.type, entry.dispatch_shape) != (
            "gh-actions",
            "main-with-input",
        ):
            why.append(
                f"its routed entry is {entry.type} with dispatch {entry.dispatch_shape}, and only "
                "gh-actions with main-with-input has a release-exact cell"
            )
        if why:
            found.append(
                f"work.validation_trust.{name} lists release-exact and is inert here: "
                f"{' and '.join(why)}, so `bh release preflight` passes no candidate and reads "
                "the local ledger as today (trust ADR Amendment RX, R5; inert, not refused)"
            )
    return found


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


def integration_branch_of(
    global_work: Mapping[str, Any] | None, hive_work: Mapping[str, Any] | None = None
) -> str:
    """The scope's ``work.integration_branch`` (per hive > global > ``main``), which every
    effective validate-ref base must clear (bh-am7yv4)."""
    return str(_setting(global_work, hive_work, "integration_branch") or _DEFAULT_INTEGRATION)


def remote_namespace_problems(
    global_work: Mapping[str, Any] | None, hive_work: Mapping[str, Any] | None = None
) -> list[str]:
    """Why the scope's MERGED, enabled ``work.validation_remote`` cannot push under its
    validate-ref namespace (bh-am7yv4): its ``ref_prefix`` outside the effective ``ref_base``,
    or a base that overlaps the scope's own ``integration_branch``.  Each layer only passes the
    field limits at load, because a fleet ``ref_base`` meets a hive's ``ref_prefix`` and
    ``integration_branch`` only here.  Off, or a section that does not validate (schema
    validation's to report): no finding."""
    from pydantic import ValidationError

    merged = deep_merge(_section(global_work, REMOTE_KEY), _section(hive_work, REMOTE_KEY))
    if merged.get("enabled") is not True:
        return []
    try:
        remote = RemoteValidationConfig.model_validate(merged)
    except ValidationError:
        return []
    return ref_namespace_problems(
        "work.validation_remote",
        remote.ref_base,
        remote.ref_prefix,
        integration_branch=integration_branch_of(global_work, hive_work),
    )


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
    integration_branch = integration_branch_of(global_work, hive_work)
    problems.extend(remote_namespace_problems(global_work, hive_work))
    try:
        routing = effective_routing(global_work, hive_work, host_work=host_work)
    except ValidationError:
        return RoutingFindings(problems=tuple(problems))
    remote = deep_merge(_section(global_work, REMOTE_KEY), _section(hive_work, REMOTE_KEY))
    problems.extend(
        routing.problems(
            validation_remote_enabled=remote.get("enabled") is True,
            catalog=catalog,
            integration_branch=integration_branch,
        )
    )
    notes: list[str] = []
    if trust is not None:
        problems.extend(trust_type_problems(routing, trust))
        notes = inert_trust_notes(
            routing,
            trust,
            landing=str(_setting(global_work, hive_work, "landing") or _DEFAULT_LANDING),
            validation=str(_setting(global_work, hive_work, "validation") or _DEFAULT_VALIDATION),
            integration=_integration_mode(global_work, hive_work),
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


def _push_branch_filters(document: object) -> tuple[list[str], list[str]] | None:
    """The workflow's push branch filters as ``(include, exclude)`` patterns: ``include`` is
    ``["**"]`` when the push trigger has no ``branches`` filter, ``exclude`` gathers
    ``branches-ignore`` and ``!`` patterns.  ``None`` when there is no push trigger at all.
    YAML 1.1 readers turn the key ``on`` into ``True``, so both spellings are read."""
    if not isinstance(document, Mapping):
        return None
    triggers = document.get("on", document.get(True))
    if triggers == "push" or (isinstance(triggers, list) and "push" in triggers):
        return ["**"], []
    if not isinstance(triggers, Mapping) or "push" not in triggers:
        return None
    push = triggers.get("push")
    if not isinstance(push, Mapping):
        return ["**"], []

    def patterns(key: str) -> list[str]:
        value = push.get(key)
        values = value if isinstance(value, list) else [value]
        return [item for item in values if isinstance(item, str)]

    if "branches" in push:
        listed = patterns("branches")
        include = [item for item in listed if not item.startswith("!")]
        exclude = [item[1:] for item in listed if item.startswith("!")]
    elif "tags" in push or "tags-ignore" in push:
        include, exclude = [], []
    else:
        include, exclude = ["**"], []
    return include, exclude + patterns("branches-ignore")


def _covers_namespace(pattern: str, namespace: str) -> bool:
    """Whether the GitHub branch filter ``pattern`` matches every branch under ``namespace``
    (``bh/validate/``): ``**``, or ``<p>**`` where ``namespace`` starts with ``<p>``.  A ``*``
    pattern stops at ``/`` and so never covers a whole namespace."""
    if not pattern.endswith("**") or "*" in pattern[:-2] or "?" in pattern:
        return False
    return namespace.startswith(pattern[:-2])


def _could_exclude(pattern: str, namespace: str) -> bool:
    """Whether an exclusion ``pattern`` could match some branch under ``namespace``."""
    stem = pattern.split("*", 1)[0].split("?", 1)[0]
    return stem.startswith(namespace) or namespace.startswith(stem)


def trigger_checks(
    global_work: Mapping[str, Any] | None,
    hive_work: Mapping[str, Any] | None = None,
    *,
    host_work: Mapping[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """``(workflow path, ref_base)`` for every push-triggered (phase-1) workflow the scope's
    effective config relies on (bh-am7yv4): the enabled ``work.validation_remote`` lane's
    ``validate.yml``, and each enabled ``candidate-ref`` gh-actions routing entry's ``workflow``.
    A ``main-with-input`` entry is dispatched, so its push trigger does not matter.  A section
    that does not validate is schema validation's to report, so it is skipped here."""
    from pydantic import ValidationError

    pairs: list[tuple[str, str]] = []
    remote = deep_merge(_section(global_work, REMOTE_KEY), _section(hive_work, REMOTE_KEY))
    if remote.get("enabled") is True:
        try:
            pairs.append((PHASE1_WORKFLOW, RemoteValidationConfig.model_validate(remote).ref_base))
        except ValidationError:
            pass
    try:
        routing = effective_routing(global_work, hive_work, host_work=host_work)
    except ValidationError:
        routing = None
    if routing is not None and routing.enabled:
        pairs += [
            (entry.workflow, entry.ref_base)
            for entry in routing.enabled_backends()
            if isinstance(entry, GhActionsRoutingBackend) and entry.dispatch == "candidate-ref"
        ]
    return list(dict.fromkeys(pairs))


def validate_trigger_problems(
    workflow_text: str, ref_base: str, *, workflow: str = ".github/workflows/validate.yml"
) -> list[str]:
    """Why the phase-1 workflow at ``workflow`` would not start on a ref pushed under the
    effective ``ref_base`` (bh-am7yv4), with the one-line fix; empty when it would.

    The phase-1 trigger is static YAML (``on: push: branches``), and GitHub reads it from the
    pushed tree, so a repository that changes ``ref_base`` must edit it to match.  Only a
    positive ``<namespace>**`` (or wider) pattern counts; an exclusion (``!`` or
    ``branches-ignore``) that could match a ref under the base is a problem too.  An unreadable
    workflow is reported, never guessed."""
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    namespace = ref_base.removeprefix("refs/heads/")
    fix = f'set its on.push.branches to ["{namespace}**"]'
    try:
        document = YAML(typ="safe").load(workflow_text)
    except YAMLError:
        return [f"{workflow} is not valid YAML; its push trigger cannot be checked ({fix})"]
    filters = _push_branch_filters(document)
    if filters is None:
        return [f"{workflow} has no on.push trigger, so no validate ref starts it ({fix})"]
    include, exclude = filters
    covered = any(_covers_namespace(pattern, namespace) for pattern in include)
    excluded = any(_could_exclude(pattern, namespace) for pattern in exclude)
    if covered and not excluded:
        return []
    return [
        f"{workflow}: its push trigger does not match the validate-ref base {ref_base}, so a "
        f"pushed validate ref starts no run ({fix})"
    ]


__all__ = (
    "RoutingFindings",
    "check_scope",
    "effective_routing",
    "global_trust",
    "host_turns_routing_off",
    "inert_trust_notes",
    "integration_branch_of",
    "remote_namespace_problems",
    "runner_labels",
    "trust_layer_problems",
    "trigger_checks",
    "trust_type_problems",
    "validate_trigger_problems",
)
