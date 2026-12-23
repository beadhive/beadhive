"""`bh doctor`'s validation routing report: the routing table, the inert notes and the shadow
agreement report (routing ADR item 7; trust ADR section 8).

Read-only and offline.  It reads the loaded config (global layer, each hive's layer, this host's
layer) and, per hive, the files the trust seam and the ingest pass already wrote under
``<git-private>/validation``; it starts no run, opens no network connection and resolves no
credential.

* **The routing table** is each scope's EFFECTIVE ``work.validation_routing`` (the hive's section
  merged over the global one, then this host's one-way ``enabled: false``), one row per entry in
  priority order, with the trust entry of the same name beside it.
* **Problems and notes** are the config checks' own: ``validation_routing_problems`` (refusals)
  and ``validation_routing_notes`` (a trust name no entry of the hive carries, and an
  ``accept``-mode remote entry in a ``pr`` or ``loose`` hive, operator decision OD1 = A).  They
  are listed here verbatim, so the doctor shows exactly what the router and the seam see.
* **Warnings** are this report's own observations, each checked against the code it names.
* **The shadow report** is :func:`~.modules.work.application.shadow_report.build_report` over
  one hive's trust reports and its executed local runs.
* **Capacity skips** are each hive's last ``at capacity N/M`` skip per entry, as the router
  recorded it in the route ledger (:func:`capacity_skips_for_root`): one line each.

Silent when nothing is configured: routing off everywhere, no trust entry, nothing to report.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..modules.config.application import validation_routing as routing_config
from ..modules.config.contracts import (
    GhActionsRoutingBackend,
    ValidationRoutingConfig,
    ValidationTrustConfig,
)
from ..modules.work.application import shadow_report
from ..modules.work.application.route_ledger import read_capacity_skips
from ..modules.work.application.trust_policy import inert_remote_red_notes
from .attested_validation import trusted_root_path

__all__ = [
    "LocalRuns",
    "capacity_skips_for_root",
    "local_verdict_reader",
    "render",
    "routing_report",
    "shadow_for_root",
]

#: The identity a phase-1 (``validate.yml``) verdict names: ``bootstrap.remote_validation``'s
#: default.  The phase-2 workflow passes the entry's name instead (bh-gbbdbz).
_VERDICT_BACKEND = "gh-actions"


def _work(document) -> Mapping:
    work = document.get("work") if isinstance(document, Mapping) else None
    return work if isinstance(work, Mapping) else {}


def _trust(global_work: Mapping) -> dict[str, ValidationTrustConfig] | None:
    try:
        return routing_config.global_trust(global_work)
    except ValueError:  # a pydantic ValidationError is a ValueError too
        return None


def _trusted_root_state(rule: ValidationTrustConfig, home: Path | None) -> str:
    pin = rule.pins.trusted_root_sha256
    if not pin:
        return "unpinned"
    if home is None:
        return "pinned"
    path = trusted_root_path(pin, home=home)
    return "installed" if path is not None and path.is_file() else "missing"


def _trust_row(rule: ValidationTrustConfig | None, entry, home: Path | None) -> dict | None:
    if entry.type == "local":
        return None  # a local entry counts at every column with no trust entry
    if rule is None:
        return {"mode": "off", "configured": False}
    row = {
        "configured": True,
        "type_matches": rule.type == entry.type,
        "mode": rule.mode,
        "accept_at": list(rule.accept_at),
        "accept_keys": list(rule.accept_keys),
        "validator_digests": len(rule.validator_digests),
        "trusted_root": _trusted_root_state(rule, home),
    }
    if rule.on_remote_red != "local" or rule.on_remote_red_keys:
        # Amendment RR.1: shown only when set, so the default row is what it was.
        row["on_remote_red"] = rule.on_remote_red
        row["on_remote_red_keys"] = dict(sorted(rule.on_remote_red_keys.items()))
    return row


def _row(entry, trust: Mapping[str, ValidationTrustConfig] | None, home: Path | None) -> dict:
    row: dict = {
        "name": entry.name,
        "type": entry.type,
        "enabled": entry.enabled,
        "dispatch": entry.dispatch_shape,
        "keys": list(entry.accepts.keys) if entry.accepts.keys is not None else None,
        "max_expected_s": entry.accepts.max_expected_s,
        "trust": _trust_row(trust.get(entry.name) if trust is not None else None, entry, home),
    }
    if isinstance(entry, GhActionsRoutingBackend):
        row.update(
            repository=entry.repository,
            max_parallel=entry.max_parallel,
            shards=dict(entry.shards),
            token_ref=entry.token_ref is not None,
        )
    return row


def _table_warnings(routing: ValidationRoutingConfig) -> list[str]:
    """Observations about the table that the config checks do not make."""
    found = []
    for entry in routing.enabled_backends():
        if not isinstance(entry, GhActionsRoutingBackend):
            continue
        if entry.dispatch == "candidate-ref" and entry.name != _VERDICT_BACKEND:
            found.append(
                f"entry {entry.name!r} is candidate-ref but not named {_VERDICT_BACKEND!r}: "
                f"the phase-1 workflow's v1 shard verdicts name backend {_VERDICT_BACKEND!r}, so "
                "the router's identity check refuses them and the key runs locally (fails closed); "
                "only validate-dispatch.yml (main-with-input) passes the entry name as --backend"
            )
        if entry.token_ref is not None:
            found.append(
                f"entry {entry.name!r} sets token_ref: fnox resolution is not wired for routed "
                "entries yet, so the entry probes unhealthy and the router skips it"
            )
    return found


def _scope(
    label: str,
    global_work: Mapping,
    hive_work: Mapping | None,
    host_work: Mapping,
    trust: Mapping[str, ValidationTrustConfig] | None,
    home: Path | None,
) -> dict:
    try:
        routing = routing_config.effective_routing(global_work, hive_work, host_work=host_work)
    except ValueError:
        return {"scope": label, "valid": False, "enabled": False, "backends": [], "warnings": []}
    return {
        "scope": label,
        "valid": True,
        "enabled": routing.enabled,
        "advisory_shadow": routing.advisory_shadow,
        "backends": [_row(entry, trust, home) for entry in routing.backends],
        "warnings": _table_warnings(routing) if routing.enabled else [],
    }


def routing_report(
    cfg,
    host=None,
    *,
    problems: Sequence[str] = (),
    notes: Sequence[str] = (),
    home: Path | None = None,
) -> dict:
    """The doctor fragment: ``{configured, scopes, problems, notes}`` (JSON-able).

    ``problems`` and ``notes`` are the config checks' own findings
    (``config_validate.validation_routing_problems`` / ``validation_routing_notes``), passed in
    because this edge imports no legacy module.

    ``configured`` is false, and the report silent, when no scope has a routing entry or a trust
    entry and no finding exists."""
    raw = dict(cfg) if isinstance(cfg, Mapping) else {}
    global_work, host_work = _work(raw), _work(host)
    trust = _trust(global_work)
    scopes = [_scope("work", global_work, None, host_work, trust, home)]
    for index, entry in enumerate(raw.get("managed_repos") or []):
        if not isinstance(entry, Mapping) or not _work(entry).get(routing_config.ROUTING_KEY):
            continue
        label = entry.get("prefix") or entry.get("repo") or str(index)
        scopes.append(
            _scope(
                f"managed_repos[{index}] ({label})",
                global_work,
                _work(entry),
                host_work,
                trust,
                home,
            )
        )
    problems, notes = list(problems), list(notes)
    notes.extend(note for note in inert_remote_red_notes(trust or {}) if note not in notes)
    configured = bool(
        problems
        or notes
        or trust
        or any(scope["backends"] or scope["enabled"] or not scope["valid"] for scope in scopes)
    )
    return {
        "configured": configured,
        "scopes": scopes if configured else [],
        "problems": problems,
        "notes": notes,
    }


# ---- the shadow report ----------------------------------------------------------------------


@dataclass(frozen=True)
class LocalRuns:
    """How the report reads a hive's local runs (injected: this edge imports no legacy module).

    ``runs(tree, cmd_hash)`` is every run manifest of that identity
    (``validation_records.matching_runs``); ``is_green`` the qualifying-green predicate
    (``validation_records.is_qualifying_green``); ``infrastructure`` the reasons that are not a
    verdict (``validation_records.INFRASTRUCTURE_REASONS``)."""

    runs: Callable[[str, str], list[dict]]
    is_green: Callable[[dict], bool]
    infrastructure: frozenset[str]
    #: ``release_bumps()``: ``{R: B}`` for every ``bump:`` commit B on the integration branch
    #: and its parent R (the release-exact bar's real bumps).  Called only when there is
    #: ``release-exact`` evidence; ``None`` knows no bump.
    release_bumps: Callable[[], Mapping[str, str]] | None = None


def local_verdict_reader(local: LocalRuns) -> shadow_report.LocalVerdict:
    """``local_verdict(tree, cmd_hash)`` over a hive's executed local runs (the module docstring
    of :mod:`~..modules.work.application.shadow_report` says what counts)."""

    def read(tree: str, cmd_hash: str) -> str | None:
        runs = [
            run
            for run in local.runs(tree, cmd_hash)
            if run.get("lifecycle") == "completed" and not _imported(run)
        ]
        if not runs:
            return None
        newest = max(
            runs, key=lambda run: (str(run.get("finished_at") or ""), str(run.get("run_id")))
        )
        if local.is_green(newest):
            return "green"
        if newest.get("verdict") == "red" and newest.get("reason") not in local.infrastructure:
            return "red"
        return None

    return read


def _imported(run: dict) -> bool:
    provenance = run.get("provenance")
    return (isinstance(provenance, dict) and provenance.get("kind") == "legacy_import") or run.get(
        "phase"
    ) in {"legacy-ledger-import", "legacy-triage-import"}


def shadow_for_root(
    validation_root: Path | None, local: LocalRuns, *, now: dt.datetime | None = None
) -> shadow_report.ShadowReport | None:
    """The shadow report under one hive's ``<git-private>/validation``, or ``None`` when it has
    no trust report and no shadow finish record (or no such directory).  ``now`` is S1's clock
    (default: the current time); the S1-S8 bar is built only with ``finish-exact`` evidence."""
    if validation_root is None:
        return None
    reports, skipped = shadow_report.read_trust_reports(validation_root)
    finishes = shadow_report.read_finish_records(validation_root)
    accepts = shadow_report.read_attested_release_exact(validation_root)
    if not reports and not skipped and not finishes and not accepts:
        return None
    return shadow_report.build_report(
        reports,
        shadow_report.read_remote_reds(validation_root),
        local_verdict_reader(local),
        skipped=skipped,
        finishes=finishes,
        stage1_first_accept=shadow_report.read_attested_submit_first(validation_root),
        now=(now or dt.datetime.now(dt.UTC)).isoformat(),
        release_accepts=accepts,
        release_bumps=local.release_bumps,
    )


def capacity_skips_for_root(validation_root: Path | None) -> list[dict]:
    """The last capacity skip per routing entry recorded in one hive's route ledger
    (``<git-private>/validation/routes``), oldest first: ``{"entry", "reason", "key", "at"}``
    with ``at`` an ISO-8601 UTC time.  Empty when nothing was recorded."""
    if validation_root is None:
        return []
    from .validation_routing import ROUTES_DIR

    skips = read_capacity_skips(validation_root / ROUTES_DIR)
    return [
        {
            "entry": name,
            "reason": skip["reason"],
            "key": skip["key"],
            "at": dt.datetime.fromtimestamp(skip["at"], dt.UTC).isoformat(timespec="seconds"),
        }
        for name, skip in sorted(skips.items(), key=lambda item: (item[1]["at"], item[0]))
    ]


# ---- rendering ------------------------------------------------------------------------------


def _keys(row: dict) -> str:
    keys = row["keys"]
    return "every key" if keys is None else ", ".join(keys)


def _trust_text(trust: dict | None) -> str:
    if trust is None:
        return "counts at every column (local)"
    if not trust["configured"]:
        return "trust: off (no work.validation_trust entry)"
    text = f"trust: {trust['mode']}"
    if trust["mode"] != "off":
        at, keys = trust["accept_at"] or "[]", trust["accept_keys"] or "[]"
        text += (
            f", accept_at {at}, accept_keys {keys}, {trust['validator_digests']} validator "
            f"digest(s), trusted root {trust['trusted_root']}"
        )
    if "on_remote_red" in trust:
        overrides = ", ".join(f"{k} {v}" for k, v in trust["on_remote_red_keys"].items())
        text += f", on_remote_red {trust['on_remote_red']}"
        text += f" (per key: {overrides})" if overrides else ""
    if not trust["type_matches"]:
        text += " (TYPE MISMATCH)"
    return text


def render(echo, data: dict) -> None:
    """Print the section through ``echo`` (a ``typer.echo``); nothing when not configured."""
    shadows = data.get("shadow") or []
    capacity = data.get("capacity_skips") or []
    if not data["configured"] and not shadows and not capacity:
        return
    echo("\n# Validation routing")
    for scope in data["scopes"]:
        state = "enabled" if scope["enabled"] else "off"
        if not scope["valid"]:
            echo(f"  ✗ {scope['scope']}: work.validation_routing does not validate")
            continue
        echo(f"  {scope['scope']}: routing {state}, {len(scope['backends'])} entr(y/ies)")
        for position, row in enumerate(scope["backends"], 1):
            skip = "" if row["enabled"] else " [disabled]"
            where = f" {row['repository']}" if "repository" in row else ""
            echo(
                f"    {position}. {row['name']} ({row['type']}, {row['dispatch']}){skip}{where}: "
                f"{_keys(row)}; {_trust_text(row['trust'])}"
            )
        for warning in scope["warnings"]:
            echo(f"    ⚠ {warning}")
    for problem in data["problems"]:
        echo(f"  ✗ {problem}")
    for note in data["notes"]:
        echo(f"  • inert: {note}")
    for hive in capacity:
        for skip in hive["skips"]:
            echo(
                f"  last capacity skip, {hive['hive']}: {skip['reason']} "
                f"(key {skip['key']}, {skip['at']})"
            )
    for shadow in shadows:
        _render_shadow(echo, shadow)


def _render_shadow(echo, shadow: dict) -> None:
    echo(
        f"  shadow agreement, {shadow['hive']} ({shadow['pairs']} pair(s), "
        f"{shadow['skipped']} unreadable)"
    )
    if not shadow["keys"]:
        echo("    (no trust reports)")
    for row in shadow["keys"]:
        by = row.get("unverified_by") or {}
        first = (
            f" (first failed check: {', '.join(f'{k} {n}' for k, n in by.items())})" if by else ""
        )
        refused = row.get(shadow_report.REFUSED_UNDER_FAIL)
        echo(
            f"    {row['entry']}/{row['key']}: agree {row['agree']}, disagree {row['disagree']}, "
            f"contradicted green {row['contradicted_green']}, unverified {row['unverified']}"
            f"{first}, pending {row['pending']}"
            + (f", refused under fail {refused}" if refused else "")
        )
    for pair in shadow["contradicted_green"]:
        echo(
            f"    ✗ contradicted green: {pair['entry']}/{pair['key']} tree {pair['tree'][:12]} "
            f"cmd_hash {pair['cmd_hash']}"
        )
    if shadow.get("bar"):
        _render_bar(echo, shadow["bar"])
    if shadow.get("release_bar"):
        _render_release_bar(echo, shadow["release_bar"])


def _seconds(value) -> str:
    return "n/a" if value is None else f"{value:.0f}s"


def _render_bar(echo, bar: dict) -> None:
    """The finish-exact shadow bar (trust ADR Amendment S1B, 1b.6): every row with its count,
    its threshold and met / not met; S3, S4 and S6 per key; the informational figures."""
    echo("    finish-exact shadow bar (S1-S8; the operator decides, the report only counts)")
    for row in bar["rows"]:
        state = "met" if row["met"] else "not met"
        if row["id"] == "S4" and row["met"]:
            # S4 is per key: one key meeting does not make the whole row "met".
            state = f"{row['count']} of {len(row['keys'])} keys meet"
        echo(
            f"      {row['id']} {row['name']}: {row['count']} (threshold {row['threshold']}): "
            f"{state}"
        )
        if row["detail"]:
            echo(f"        {row['detail']}")
        for key in row["keys"]:
            echo(
                f"        {row['id']} {key['key']}: {key['count']} (threshold {key['threshold']}): "
                f"{'met' if key['met'] else 'not met'}; {key['detail']}"
            )
        for reset in row.get("resets", []):
            echo(
                f"        ✗ reset by contradicted green: {reset['key']} (epic {reset['epic']}, "
                f"M {str(reset['merge'])[:12]})"
            )
        for gap in row.get("no_completed_run", []):
            echo(
                f"        no completed run: epic {gap['epic']}, M {str(gap['merge'])[:12]} "
                "(neither counts nor resets)"
            )
        for gap in row.get("unverified", []):
            echo(
                f"        unverified pair: epic {gap['epic']}, M {str(gap['merge'])[:12]} "
                "(neither counts nor resets)"
            )
    info = bar["informational"]
    share = info["stale_share"]
    echo(
        f"      informational: candidate-to-verdict p50 {_seconds(info['wall_p50_s'])}, "
        f"p90 {_seconds(info['wall_p90_s'])} ({info['wall_samples']} sample(s)); stale share "
        f"{'n/a' if share is None else f'{share:.0%}'} "
        f"({info['stale_finishes']} of {info['finishes_recorded']} finish(es))"
    )
    for gap in info["stale_without_executed_pair"]:
        echo(
            f"      stale finish with no executed pair (not agreement): epic {gap['epic']}, "
            f"M {str(gap['merge'])[:12]}"
        )


def _render_release_bar(echo, bar: dict) -> None:
    """The release-exact shadow bar (trust ADR Amendment RX, RX.8): every row with its count,
    its threshold and met / not met; X3, X4, X5 and X10 per key; the informational figures."""
    echo("    release-exact shadow bar (X1-X10; the operator decides, the report only counts)")
    for row in bar["rows"]:
        state = "met" if row["met"] else "not met"
        if row["id"] in ("X4", "X10") and row["met"]:
            # Per key rows: one key meeting does not make every key eligible.
            state = f"{row['count']} of {len(row['keys'])} keys meet"
        echo(
            f"      {row['id']} {row['name']}: {row['count']} (threshold {row['threshold']}): "
            f"{state}"
        )
        if row["detail"]:
            echo(f"        {row['detail']}")
        for key in row["keys"]:
            echo(
                f"        {row['id']} {key['key']}: {key['count']} (threshold {key['threshold']}): "
                f"{'met' if key['met'] else 'not met'}; {key['detail']}"
            )
        for reset in row.get("resets", []):
            echo(
                f"        ✗ reset by contradicted green: {reset['key']} (R {reset['commit'][:12]})"
            )
        for gap in row.get("no_completed_run", []):
            echo(f"        no completed result: R {gap['commit'][:12]} (neither counts nor resets)")
    info = bar["informational"]
    echo(
        f"      informational: ingest lag p50 {_seconds(info['ingest_lag_p50_s'])}, "
        f"p90 {_seconds(info['ingest_lag_p90_s'])} ({info['lag_samples']} sample(s)); "
        f"dispatch wall {info['dispatch_wall']}; moved-main share {info['moved_main_share']}"
    )
