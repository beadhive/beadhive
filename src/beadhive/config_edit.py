"""Dotted config editing, literal parsing, and write-time validation."""

from __future__ import annotations

import json
import re
from collections.abc import MutableMapping

from pydantic import TypeAdapter
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

from .modules.config.application import plugin_settings
from .modules.config.application.resolution import deep_merge
from .modules.config.contracts import (
    SUBSET_PLACEHOLDER,
    RoutingTierConfig,
    field_default,
    literal_choices,
    suggest_key,
)
from .modules.config.domain.runtime_names import validate_runtime_name


def problem(level: str, message: str) -> dict:
    return {"level": level, "message": message}


def not_set_message(dotted: str) -> str:
    suggestion = suggest_key(dotted)
    message = f"{dotted} is not set"
    return f"{message} — did you mean '{suggestion}'?" if suggestion else message


def has_errors(problems) -> bool:
    return any(item["level"] == "error" for item in problems)


def split_key(dotted: str) -> list[str]:
    parts = [part for part in str(dotted).split(".") if part != ""]
    if not parts:
        raise ValueError(f"empty config key: {dotted!r}")
    return parts


def coerce_value(raw: str, as_json: bool = False):
    if as_json:
        return json.loads(raw)
    low = raw.lower()
    if low in ("true", "false"):
        return low == "true"
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw


def validate(api, parts: list[str], value) -> list[dict]:
    problems: list[dict] = []
    dotted = ".".join(parts)
    literal_checked = False
    if dotted == "otel.protocol" and value not in api.OTEL_PROTOCOLS:
        problems.append(
            problem(
                "error",
                f"otel.protocol must be one of {list(api.OTEL_PROTOCOLS)}, got {value!r}",
            )
        )
        literal_checked = True
    # A third-party plugin's own key may hold anything, so a refusal of it never repeats it.
    plugin_key = (
        len(parts) > 1 and parts[0] == "plugins" and plugin_settings.is_third_party(parts[1])
    )

    def got() -> str:
        return "" if plugin_key else f", got {value!r}"

    if (parts[-1] == "enabled" or dotted == "work.validation_bypass") and not isinstance(
        value, bool
    ):
        problems.append(problem("error", f"{dotted} must be a boolean (true|false){got()}"))
    if dotted == "archive.window_days" and (not isinstance(value, int) or value <= 0):
        problems.append(
            problem("error", f"archive.window_days must be a positive integer, got {value!r}")
        )
    if parts[-1] == "validate_subset" and value:
        if SUBSET_PLACEHOLDER not in str(value):
            problems.append(
                problem(
                    "error",
                    f"{dotted} must contain the {SUBSET_PLACEHOLDER} placeholder "
                    f"(where bh substitutes the failing test names){got()}",
                )
            )
    if dotted == "work.runtime":
        # A registry-validated string, not a Literal (gas-city-runtime-seam-adr.md Decision 1).

        # Strict at use: the registry (and the name's `beadhive.runtimes` entry point) decides.
        try:
            validate_runtime_name(str(value))
        except ValueError as exc:
            problems.append(problem("error", f"{dotted}: {exc}"))
    if dotted == "work.routing.tiers":
        try:
            TypeAdapter(list[RoutingTierConfig]).validate_python(value)
        except ValueError as exc:
            problems.append(problem("error", f"{dotted} is invalid: {exc}"))
    problems.extend(_temporary_verifier_problems(parts, value))
    if not literal_checked:
        choices = literal_choices(dotted)
        if choices is not None and value not in choices:
            allowed = "|".join(str(choice) for choice in choices)
            problems.append(problem("error", f"{dotted} must be one of {allowed}, got {value!r}"))
    if parts[0] not in api.KNOWN_SECTIONS:
        message = f"unknown config section '{parts[0]}' — publication requires a declared schema"
        suggestion = suggest_key(dotted)
        if suggestion:
            message += f" (did you mean '{suggestion}'?)"
        problems.append(problem("warning", message))
    return problems


_VERIFIER_KEY = ("host", "daemon", "auth", "credential_file")


def _temporary_verifier_problems(parts: list[str], value) -> list[dict]:
    """Durable config never records the daemon's bearer verifier under a temporary directory
    (bh-resac): an upgrade or reboot clears it and the daemon can no longer start."""
    if tuple(parts) != _VERIFIER_KEY[: len(parts)]:
        return []
    for part in _VERIFIER_KEY[len(parts) :]:
        if not isinstance(value, dict):
            return []
        value = value.get(part)
    if not isinstance(value, str):
        return []
    from .daemon_config import VERIFIER_RECIPE, temporary_root

    root = temporary_root(value)
    if root is None:
        return []
    return [
        problem(
            "error",
            f"{'.'.join(_VERIFIER_KEY)} {value} is under the temporary directory {root}, which "
            f"a reboot or upgrade may clear; {VERIFIER_RECIPE}",
        )
    ]


def _plugin_write_problems(cfg, written: str, *, one_layer: bool) -> tuple[bool, list[dict]]:
    """``(refused, problems)`` from the checks third-party plugins declare, for a write of
    ``written`` whose result is ``cfg``. Messages name keys and never repeat a value."""
    refused, noted = plugin_settings.write_problems(cfg, written, one_layer=one_layer)
    return bool(refused), [
        *(problem("error", row.render()) for row in refused),
        *(problem("warning", row.render()) for row in noted),
    ]


def _edited_view(api, cfg, parts: list[str], scope: str):
    """What a plugin's check judges for a persisted edit of ``cfg``: the FLEET document alone
    (it is what every host receives), or a HOST edit over the fleet layer. Only an edit that can
    reach a third-party ``plugins`` block reads the fleet layer."""
    third_party = parts[0] == "managed_repos" or (
        parts[0] == "plugins" and (len(parts) == 1 or plugin_settings.is_third_party(parts[1]))
    )
    if scope == api.SCOPE_FLEET or not third_party:
        return cfg
    try:
        fleet = api.load_fleet()
    except (api.ConfigError, OSError, YAMLError):
        return cfg  # the save below reports an unusable fleet layer itself
    return deep_merge(fleet or {}, cfg)


def descend(cfg, parts: list[str]):
    node = cfg
    for part in parts:
        if not isinstance(node, MutableMapping) or part not in node:
            return (False, None)
        node = node[part]
    return (True, node)


def literal_violations(api, cfg=None) -> list[dict]:
    cfg = cfg if cfg is not None else api.load()
    violations: list[dict] = []
    for dotted in api._leaf_paths(cfg):
        choices = literal_choices(dotted)
        if choices is None:
            continue
        found, value = api._descend(cfg, dotted.split("."))
        if found and value not in choices:
            violations.append(
                {
                    "key": dotted,
                    "value": value,
                    "choices": choices,
                    "default": field_default(dotted),
                }
            )
    return violations


#: Literal keys whose out-of-range value is REFUSED at use rather than replaced by the default,
#: so the load-time nudge must not claim the default is in effect.
REFUSED_LITERALS = {
    "worktrees.manager": "worktree create/attach/remove refuse until it is fixed",
}


def warn_literal_violations(api) -> None:
    try:
        cfg = api.load()
    except FileNotFoundError:
        return
    except api.ConfigError as exc:
        try:
            cfg = api.load_raw_for_diagnostics()
        except (YAMLError, OSError, api.ConfigError):
            # Keep the value-free usable-read rejection; ruamel's raw parse
            # exception can embed submitted YAML and must not reach logs.
            raise exc from None
    violations = api.literal_violations(cfg)
    if not violations:
        return
    for item in violations:
        allowed = "|".join(str(choice) for choice in item["choices"])
        api._warning(
            "config_literal_value_invalid",
            logger_name=api.__name__,
            key=item["key"],
            value=item["value"],
            allowed=allowed,
            effective=item["default"],
            hint=(
                f"config: {item['key']} = {item['value']!r} is not one of {allowed} "
                + (
                    f"({REFUSED_LITERALS[item['key']]})"
                    if item["key"] in REFUSED_LITERALS
                    else f"(using default {item['default']!r})"
                )
            ),
        )


def get_value(api, dotted: str, cfg=None, scope: str | None = None) -> dict:
    parts = api._split_key(dotted)
    if cfg is None:
        if scope == api.SCOPE_HOST:
            cfg = api.load_host()
        elif scope == api.SCOPE_FLEET:
            cfg = api.load_fleet()
        else:
            cfg = api.load()
    if len(parts) > 2 and parts[0] == "hives" and scope != api.SCOPE_HOST:
        from . import registry

        try:
            cfg = registry.resolve_hive(cfg, parts[1])
        except (KeyError, ValueError) as exc:
            return {"ok": False, "problems": [api._problem("error", str(exc))], "value": None}
        parts = parts[2:]
    found, value = api._descend(cfg, parts)
    if not found:
        return {
            "ok": False,
            "problems": [api._problem("error", api._not_set_message(dotted))],
            "value": None,
        }
    return {"ok": True, "problems": [], "value": value}


#: ``release.*`` keys each frame sets for itself (refused at fleet scope), and why.
_HOST_RELEASE_KEYS: dict[tuple[str, ...], str] = {
    ("preflight_defers_to_push",): "each frame opts in for its own bump preflight",
    ("lane",): "each frame holds its own release lane",
    ("local_confirm_keys",): "each frame chooses what its own releases run",
    ("lane_max_hold_seconds",): "each frame bounds its own release lane",
}


def _selects_api_route(host) -> bool:
    """True when the host mapping itself (not the environment) selects ``hq.route: api``."""
    hq = host.get("hq")
    if not isinstance(hq, MutableMapping):
        return False
    route = hq.get("route")
    return route == "api" or (route is None and hq.get("mode") == "api")


def _set_in(api, dotted: str, raw: str, as_json: bool, cfg, *, persist: bool, scope: str) -> dict:
    parts = api._split_key(dotted)
    value = api.coerce_value(raw, as_json)
    problems = api._validate(parts, value)
    if scope == api.SCOPE_FLEET and parts[:2] == ["backfill", "hives"]:
        # Per-hive backfill overlays can switch bead-writing behaviour on; they are host config
        # and a fleet push must never carry them (backfill-rerun-control-adr.md Q1).
        problems.append(
            api._problem(
                "error",
                "backfill.hives.* is host-owned (it can enable bead creation for a hive); "
                "set it with --scope host",
            )
        )
        return {"ok": False, "problems": problems, "old": None, "new": None}
    if (
        scope == api.SCOPE_FLEET
        and parts[:1] == ["release"]
        and tuple(parts[1:]) in _HOST_RELEASE_KEYS
    ):
        # Each frame opts in for its own bump preflight (bh-er64ua) and holds its own release
        # lane (bh-7yqvzp): refuse the fleet write here
        # (the SQL route refuses any host-only value too), and the reader takes the HOST layer
        # only, so a value hand-written into fleet.yaml is ignored rather than honoured.
        problems.append(
            api._problem(
                "error",
                f"release.{parts[1]} is host-owned ({_HOST_RELEASE_KEYS[tuple(parts[1:])]}); "
                "set it with --scope host",
            )
        )
        return {"ok": False, "problems": problems, "old": None, "new": None}
    if scope == api.SCOPE_FLEET and parts == ["work", "validation_run_store"]:
        # The run-record store adapter is a host-local cache choice (bh-p65vt6): each frame opts
        # in for itself, and the reader takes the HOST layer only.
        problems.append(
            api._problem(
                "error",
                "work.validation_run_store is host-owned (each frame chooses its own run-record "
                "store adapter); set it with --scope host",
            )
        )
        return {"ok": False, "problems": problems, "old": None, "new": None}
    if persist and scope == api.SCOPE_HOST:
        try:
            api._reject_fleet_override_for_key(parts, value)
        except api.ConfigError as exc:
            problems.append(api._problem("error", str(exc)))
            return {"ok": False, "problems": problems, "old": None, "new": None}
    if persist:
        cfg = (
            api.load_fleet_raw_for_repair()
            if scope == api.SCOPE_FLEET
            else api.load_host_raw_for_repair()
        )
        try:
            api._assert_mutable_schema_version(cfg, scope)
        except api.ConfigError as exc:
            problems.append(api._problem("error", str(exc)))
            return {"ok": False, "problems": problems, "old": None, "new": None}
    node = cfg
    for index, part in enumerate(parts[:-1]):
        child = node.get(part)
        if child is None:
            child = CommentedMap()
            node[part] = child
        elif not isinstance(child, MutableMapping):
            here = ".".join(parts[: index + 1])
            problems.append(api._problem("error", f"cannot descend into '{here}': it is a scalar"))
            return {"ok": False, "problems": problems, "old": None, "new": None}
        node = child
    leaf = parts[-1]
    old = node.get(leaf)
    if api._has_errors(problems):
        return {"ok": False, "problems": problems, "old": old, "new": None}
    node[leaf] = value
    if persist:
        refused, found = _plugin_write_problems(
            _edited_view(api, cfg, parts, scope),
            ".".join(parts),
            one_layer=scope == api.SCOPE_FLEET,
        )
        problems.extend(found)
        if refused:
            return {"ok": False, "problems": problems, "old": old, "new": None}
    if persist and scope == api.SCOPE_HOST and parts[0] == "hq" and _selects_api_route(cfg):
        # An api host reads fleet-wide truth through the hq-service, and a host config that
        # still carries the scaffolded fleet-only keys would fail every later command (bh-9ifub).
        for path in api.fleet_override_violations(cfg):
            api._delete_leaf_pruning_empty(cfg, path)
            problems.append(
                api._problem(
                    "warning",
                    f"removed fleet-only key {path} from the host config (hq.route is api: "
                    "fleet-wide truth comes from the HQ, not this host)",
                )
            )
    if persist and scope != api.SCOPE_FLEET:
        frozen = api._host_runtime_freeze(cfg)
        if frozen is not None:
            problems.append(api._problem("error", frozen))
            return {"ok": False, "problems": problems, "old": old, "new": None}
    if persist:
        try:
            api.save_fleet(cfg) if scope == api.SCOPE_FLEET else api.save(cfg)
        except api.ConfigError as exc:
            problems.append(api._problem("error", str(exc)))
            return {"ok": False, "problems": problems, "old": old, "new": None}
    return {"ok": True, "problems": problems, "old": old, "new": value}


def set_value(api, dotted: str, raw: str, as_json: bool = False, cfg=None, scope=None) -> dict:
    persist = cfg is None
    parts = api._split_key(dotted)
    if persist and len(parts) > 2 and parts[0] == "hives":
        if scope not in (None, api.SCOPE_FLEET):
            return {
                "ok": False,
                "problems": [
                    api._problem("error", "hives.<id> overrides are fleet-owned; use --scope fleet")
                ],
                "old": None,
                "new": None,
            }
        return set_hive_value(api, parts[1], ".".join(parts[2:]), raw, as_json)
    scope = scope or api.SCOPE_HOST
    if not persist:
        return _set_in(api, dotted, raw, as_json, cfg, persist=False, scope=scope)
    with api._write_transaction(scope):
        return _set_in(api, dotted, raw, as_json, None, persist=True, scope=scope)


def set_hive_value(api, hive_id: str, dotted: str, raw: str, as_json: bool = False) -> dict:
    """Set one schema-backed value on a managed hive entry in a single fleet mutation."""
    from . import registry

    with api._write_transaction(api.SCOPE_FLEET):
        cfg = api.load_fleet_raw_for_repair()
        try:
            api._assert_mutable_schema_version(cfg, api.SCOPE_FLEET)
        except api.ConfigError as exc:
            return {
                "ok": False,
                "problems": [api._problem("error", str(exc))],
                "old": None,
                "new": None,
            }
        try:
            entry = registry.resolve_hive(cfg, hive_id)
        except (KeyError, ValueError) as exc:
            return {
                "ok": False,
                "problems": [api._problem("error", str(exc))],
                "old": None,
                "new": None,
            }
        result = _set_in(
            api,
            dotted,
            raw,
            as_json,
            entry,
            persist=False,
            scope=api.SCOPE_FLEET,
        )
        if result["ok"]:
            index = next(i for i, row in enumerate(cfg["managed_repos"]) if row is entry)
            written = f"managed_repos[{index}]." + ".".join(api._split_key(dotted))
            refused, found = _plugin_write_problems(cfg, written, one_layer=True)
            result["problems"] = [*result["problems"], *found]
            if refused:
                return {**result, "ok": False, "new": None}
            try:
                api.save_fleet(cfg)
            except api.ConfigError as exc:
                return {
                    "ok": False,
                    "problems": [api._problem("error", str(exc))],
                    "old": result["old"],
                    "new": None,
                }
        return result


def _unset_in(api, dotted: str, cfg, *, persist: bool, scope: str) -> dict:
    parts = api._split_key(dotted)
    if persist:
        cfg = (
            api.load_fleet_raw_for_repair()
            if scope == api.SCOPE_FLEET
            else api.load_host_raw_for_repair()
        )
        try:
            api._assert_mutable_schema_version(cfg, scope)
        except api.ConfigError as exc:
            return {
                "ok": False,
                "problems": [api._problem("error", str(exc))],
                "old": None,
                "new": None,
            }
    chain = [cfg]
    node = cfg
    for part in parts[:-1]:
        child = node.get(part) if isinstance(node, MutableMapping) else None
        if not isinstance(child, MutableMapping):
            return {
                "ok": False,
                "problems": [api._problem("error", api._not_set_message(dotted))],
                "old": None,
                "new": None,
            }
        node = child
        chain.append(node)
    leaf = parts[-1]
    if not isinstance(node, MutableMapping) or leaf not in node:
        return {
            "ok": False,
            "problems": [api._problem("error", f"{dotted} is not set")],
            "old": None,
            "new": None,
        }
    old = node[leaf]
    del node[leaf]
    for ancestor in range(len(parts) - 1, 0, -1):
        if chain[ancestor]:
            break
        del chain[ancestor - 1][parts[ancestor - 1]]
    if persist and scope != api.SCOPE_FLEET:
        frozen = api._host_runtime_freeze(cfg)
        if frozen is not None:
            return {
                "ok": False,
                "problems": [api._problem("error", frozen)],
                "old": old,
                "new": None,
            }
    if persist:
        try:
            api.save_fleet(cfg) if scope == api.SCOPE_FLEET else api.save(cfg)
        except api.ConfigError as exc:
            return {
                "ok": False,
                "problems": [api._problem("error", str(exc))],
                "old": old,
                "new": None,
            }
    return {"ok": True, "problems": [], "old": old, "new": None}


def unset_value(api, dotted: str, cfg=None, scope: str | None = None) -> dict:
    persist = cfg is None
    scope = scope or api.SCOPE_HOST
    if not persist:
        return _unset_in(api, dotted, cfg, persist=False, scope=scope)
    with api._write_transaction(scope):
        return _unset_in(api, dotted, None, persist=True, scope=scope)


def set_hive_feature_flag(api, entry, feature: str, enabled: bool) -> dict:
    problems = api._validate([feature, "enabled"], enabled)
    if api._has_errors(problems):
        return {"ok": False, "problems": problems, "old": None, "new": None}
    sub = entry.get(feature)
    if sub is None:
        sub = CommentedMap()
        sub.fa.set_flow_style()
        entry[feature] = sub
    elif not isinstance(sub, MutableMapping):
        error = api._problem("error", f"cannot descend into '{feature}': it is a scalar")
        return {"ok": False, "problems": problems + [error], "old": None, "new": None}
    old = sub.get("enabled")
    sub["enabled"] = enabled
    return {"ok": True, "problems": problems, "old": old, "new": enabled}
