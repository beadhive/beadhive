"""Settings of third-party plugins: ``plugins.<plugin_id>``, host-wide and per hive (bh-ztn8n).

A plugin owns exactly ``plugins.<plugin_id>`` (plugin-kernel-v1-adr.md section 6). The effective
settings of one hive are the top-level block with the hive's
``managed_repos[].plugins.<plugin_id>`` block merged over it: mappings merge key by key, lists
and scalars replace, and the hive value wins.

A plugin may declare how its settings are checked with a ``beadhive.plugin_settings`` entry point
named after its plugin id, whose object is a JSON Schema (Draft 2020-12) mapping or a callable
with no arguments that returns one. The check is declared as data, not as a function over the
values, so Beadhive writes every message itself from the failing key and the schema's own
constraint. **A refused value is never repeated**, and nothing a validator or the plugin raised
is chained or printed (only the exception's type name).

The fleet document is only one layer: each host may add its own keys to a block. So where it is
judged alone (publication, and a ``--scope fleet`` write) a failure that added keys could cure
is not a refusal (:attr:`SettingsProblem.completable`).

Config LOAD never looks an entry point up, so a missing or broken plugin never stops a config
from loading, and settings never enable or select anything. A check runs only where its value is
used or written: :func:`read`, :func:`check_config` (``bh config validate``),
:func:`write_problems` (``bh config set``) and :func:`publication_problems` (HQ publication).
A declared check that cannot be loaded or run fails closed.

Pure but for the entry-point lookup: this module reads no file and no environment.
"""

from __future__ import annotations

import importlib.metadata
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from beadhive_plugins.outside_code import note_import

from ..contracts import PLUGIN_ID_RE, RESERVED_PLUGIN_IDS
from .resolution import deep_merge

ENTRY_POINT_GROUP = "beadhive.plugin_settings"

#: Keywords whose constraint is part of the plugin's declaration, so it can be printed.
_PRINTABLE_CONSTRAINTS = frozenset(
    {
        "type",
        "enum",
        "const",
        "pattern",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
    }
)

#: Keywords that fail for want of keys anywhere; the unions do only when they judge the block
#: as a whole.
_NEEDS_KEYS = frozenset({"required", "dependentRequired", "minProperties"})
_UNIONS = frozenset({"anyOf", "oneOf"})

_NOT_A_MAPPING = "must be a mapping of settings"
_MISSING = "required by the plugin's check but not set"
_NOT_DECLARED = "not a setting the plugin's check allows"

EntryPoints = Callable[..., Any]


@dataclass(frozen=True, slots=True)
class SettingsProblem:
    """One refused setting. ``key`` is only for matching it against a write; ``shown`` and
    ``reason`` are the printable parts and never hold a value."""

    shown: str
    reason: str
    key: str = field(repr=False, default="")
    #: The declared check itself is unusable, so nothing under this block can be judged.
    broken: bool = False
    #: Keys that another layer may add could cure it, so one layer alone cannot be refused for it.
    completable: bool = False
    #: Only keys not there yet would cure it, so a write on the way to them goes through.
    awaits_keys: bool = False

    def render(self) -> str:
        return f"{self.shown}: {self.reason}"


class PluginSettingsError(ValueError):
    """A plugin's settings were refused. Names the keys, never the values."""

    def __init__(self, problems: tuple[SettingsProblem, ...]):
        self.problems = problems
        super().__init__("plugin settings refused: " + "; ".join(p.render() for p in problems))


def is_third_party(plugin_id: object) -> bool:
    """True for an id a third-party plugin may own (a plugin id that is not built in)."""
    return (
        isinstance(plugin_id, str)
        and PLUGIN_ID_RE.fullmatch(plugin_id) is not None
        and plugin_id not in RESERVED_PLUGIN_IDS
    )


def _plain(node: Any) -> Any:
    if isinstance(node, Mapping):
        return {key: _plain(value) for key, value in node.items()}
    if isinstance(node, (list, tuple)):
        return [_plain(item) for item in node]
    return node


def _plugins_of(node: Any) -> Mapping[str, Any]:
    block = node.get("plugins") if isinstance(node, Mapping) else None
    return block if isinstance(block, Mapping) else {}


def _hives(cfg: Any) -> Iterator[tuple[int, Mapping[str, Any]]]:
    rows = cfg.get("managed_repos") if isinstance(cfg, Mapping) else None
    if isinstance(rows, list):
        yield from ((i, row) for i, row in enumerate(rows) if isinstance(row, Mapping))


def _mapping(node: Any) -> Mapping[str, Any]:
    return node if isinstance(node, Mapping) else {}


def configured_blocks(cfg: Any) -> dict[str, list[str]]:
    """Third-party plugin id -> the key of every block that configures it, host-wide first."""
    found: dict[str, list[str]] = {}
    for plugin_id, block in _plugins_of(cfg).items():
        if is_third_party(plugin_id) and block is not None:
            found.setdefault(plugin_id, []).append(f"plugins.{plugin_id}")
    for index, entry in _hives(cfg):
        for plugin_id in _plugins_of(entry):
            if is_third_party(plugin_id):
                block_key = f"managed_repos[{index}].plugins.{plugin_id}"
                found.setdefault(plugin_id, []).append(block_key)
    return found


# ---- the declared check -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Check:
    validator: Any = None
    names: frozenset[str] = frozenset()
    #: Why the declared check is unusable (value-free); empty when it can run.
    unusable: str = ""


def _walk(node: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(node, Mapping):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)


def _declared_names(schema: Mapping[str, Any]) -> frozenset[str]:
    """Every setting name the plugin's schema itself spells out."""
    names: set[str] = set()
    for node in _walk(schema):
        properties = node.get("properties")
        if isinstance(properties, Mapping):
            names.update(str(name) for name in properties)
        required = node.get("required")
        if isinstance(required, (list, tuple)):
            names.update(name for name in required if isinstance(name, str))
    return frozenset(names)


def _has_remote_ref(schema: Mapping[str, Any]) -> bool:
    return any(
        isinstance(node.get(keyword), str) and not node[keyword].startswith("#")
        for node in _walk(schema)
        for keyword in ("$ref", "$dynamicRef")
    )


#: Where a JSON Schema holds subschemas: a mapping of them, one, or a list.
_SCHEMA_MAPS = ("$defs", "definitions", "dependentSchemas", "properties", "patternProperties")
_SCHEMA_VALUES = (
    "additionalProperties",
    "contains",
    "contentSchema",
    "else",
    "if",
    "items",
    "not",
    "propertyNames",
    "then",
    "unevaluatedItems",
    "unevaluatedProperties",
)
_SCHEMA_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")


def _keyed_refusals(schema: Any) -> Any:
    """The same schema with each ``false`` property schema written as ``{"not": {}}``, which
    means the same: jsonschema's error for a ``false`` schema loses the key's name."""
    if not isinstance(schema, Mapping):
        return schema
    rewritten = dict(schema)
    for keyword in _SCHEMA_MAPS:
        if isinstance(rewritten.get(keyword), Mapping):
            by_key = keyword in ("properties", "patternProperties")
            rewritten[keyword] = {
                name: {"not": {}} if by_key and sub is False else _keyed_refusals(sub)
                for name, sub in rewritten[keyword].items()
            }
    for keyword in _SCHEMA_VALUES:
        if keyword in rewritten:
            rewritten[keyword] = _keyed_refusals(rewritten[keyword])
    for keyword in _SCHEMA_LISTS:
        if isinstance(rewritten.get(keyword), (list, tuple)):
            rewritten[keyword] = [_keyed_refusals(sub) for sub in rewritten[keyword]]
    return rewritten


def _build_check(declared: Any) -> _Check:
    from jsonschema import Draft202012Validator

    if not isinstance(declared, Mapping):
        return _Check(unusable="its settings check is not a JSON Schema mapping")
    if _has_remote_ref(declared):
        return _Check(unusable="its settings check uses a $ref outside its own schema")
    Draft202012Validator.check_schema(declared)
    validator = Draft202012Validator(_keyed_refusals(declared))
    return _Check(validator=validator, names=_declared_names(declared))


def _load_check(plugin_id: str, entry_points: EntryPoints) -> _Check | None:
    """The check ``plugin_id`` declares, importing ONLY the entry point named after it; ``None``
    when no installed package declares one. Nothing the plugin raises escapes."""
    try:
        matches = [ep for ep in entry_points(group=ENTRY_POINT_GROUP) if ep.name == plugin_id]
        if not matches:
            return None
        if len({ep.value for ep in matches}) > 1:
            return _Check(unusable="more than one installed package declares its settings check")
        note_import(getattr(matches[0], "value", ""))
        declared = matches[0].load()
        return _build_check(declared() if callable(declared) else declared)
    except (Exception, SystemExit) as exc:  # third-party code: its message may hold anything
        return _Check(unusable=f"its settings check failed to load ({type(exc).__name__})")


def _constraint(error: Any) -> str:
    keyword = error.validator
    if keyword is None:
        return "refused by the plugin's check"
    if keyword == "not" and error.validator_value == {}:  # nothing is allowed here
        return _NOT_DECLARED
    if keyword in _PRINTABLE_CONSTRAINTS:
        # ``validator_value`` is the schema's side of the comparison, never the instance's.
        declared = json.dumps(error.validator_value, default=str)
        return f"refused by the plugin's check ({keyword}: {declared})"
    return f"refused by the plugin's check ({keyword})"


def _branches(error: Any) -> list[list[Any]]:
    """The causes of an ``anyOf``/``oneOf`` failure, one list per branch."""
    branches: dict[Any, list[Any]] = {}
    for cause in error.context:
        branches.setdefault(cause.relative_schema_path[0], []).append(cause)
    return list(branches.values())


def _narrowed(error: Any) -> Iterator[Any]:
    """An ``anyOf``/``oneOf`` failure as the errors of the one branch whose type fits the value
    (the shape of an optional setting, ``Model | None``), so the key at fault is the one named;
    any other failure as itself."""
    if error.validator in _UNIONS and error.context:
        here = tuple(error.absolute_path)
        fitting = [
            causes
            for causes in _branches(error)
            if not any(c.validator == "type" and tuple(c.absolute_path) == here for c in causes)
        ]
        if len(fitting) == 1:
            for cause in fitting[0]:
                yield from _narrowed(cause)
            return
    yield error


def _wants_only_keys(error: Any) -> bool:
    """True when adding keys could cure ``error``: it is a lack of keys, or a union one of whose
    branches fails for nothing else."""
    if error.validator in _NEEDS_KEYS:
        return True
    return (
        error.validator in _UNIONS
        and bool(error.context)
        and any(all(_wants_only_keys(c) for c in causes) for causes in _branches(error))
    )


@dataclass(frozen=True, slots=True)
class _Failure:
    """One failing key of a view, before it is named at a layer."""

    path: tuple[Any, ...]
    reason: str
    completable: bool = False
    awaits_keys: bool = False
    #: A declared setting left "unevaluated", which a failing sibling subschema also causes.
    echo: bool = False


def _node(instance: Any, path: Iterable[Any]) -> Any:
    for part in path:
        instance = instance[part]
    return instance


def _unevaluated(error: Any, check: _Check) -> list[Any]:
    """The keys an ``unevaluatedProperties`` failure is about. jsonschema reports it on the
    object, so ask the helper it decides with; without it the failure stays on the object."""
    try:
        from jsonschema._utils import find_evaluated_property_keys_by_schema

        evaluated = find_evaluated_property_keys_by_schema(
            check.validator, error.instance, error.schema
        )
        return [name for name in error.instance if name not in evaluated]
    except (ImportError, AttributeError, TypeError):
        return []


def _failures(error: Any, check: _Check, root: Any) -> Iterator[_Failure]:
    """The failing keys of one validation error. The error's own message is never used: it
    repeats the refused instance."""
    path = tuple(error.absolute_path)
    instance = error.instance
    completable = error.validator in _NEEDS_KEYS or (not path and error.validator in _UNIONS)
    awaits = completable or _wants_only_keys(error)
    if "propertyNames" in error.relative_schema_path and isinstance(instance, str):
        held = _node(root, path)
        if isinstance(held, Mapping) and instance in held:  # the instance is the key itself
            yield _Failure((*path, instance), f"its name is {_constraint(error)}")
            return
    if error.validator == "required" and isinstance(instance, Mapping):
        for name in error.validator_value:
            if name not in instance:
                yield _Failure((*path, name), _MISSING, completable, awaits)
        return
    if (
        error.validator == "additionalProperties"
        and error.validator_value is False
        and isinstance(instance, Mapping)
    ):
        declared = error.schema.get("properties") or {}
        patterns = error.schema.get("patternProperties") or {}
        for name in instance:
            if name not in declared and not any(re.search(p, str(name)) for p in patterns):
                yield _Failure((*path, name), _NOT_DECLARED)
        return
    if error.validator == "unevaluatedProperties":
        names = _unevaluated(error, check)
        closed = error.validator_value is False
        for name in names:
            reason = _NOT_DECLARED if closed else _constraint(error)
            yield _Failure((*path, name), reason, echo=name in check.names)
        if names:
            return
    yield _Failure(path, _constraint(error), completable, awaits)


def _without_echoes(failures: list[_Failure]) -> list[_Failure]:
    """``failures`` without the "unevaluated" rows of declared settings that only reflect a
    subschema still waiting for keys (JSON Schema evaluates nothing in a failed subschema)."""
    others = [failure for failure in failures if not failure.echo]
    if others and all(failure.awaits_keys for failure in others):
        return others
    return failures


# ---- views --------------------------------------------------------------------------


def _holds(node: Any, path: tuple[Any, ...]) -> bool:
    for part in path:
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        elif isinstance(node, list) and isinstance(part, int) and part < len(node):
            node = node[part]
        else:
            return False
    return True


def _key(block: str, path: tuple[Any, ...]) -> str:
    return block + "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path)


def _shown_key(block: str, path: tuple[Any, ...], names: frozenset[str]) -> str:
    """The printable key. A plugin's direct settings and the names its schema declares are
    shown; any deeper undeclared key is the content of a map-valued setting, so it is not."""
    shown = block
    for depth, part in enumerate(path):
        if isinstance(part, int):
            shown += f"[{part}]"
        else:
            shown += f".{part}" if depth == 0 or part in names else ".<item>"
    return shown


def _view_problems(
    check: _Check,
    instance: Any,
    *,
    block: str,
    inherited: tuple[str, Any] | None = None,
    own: Any = None,
) -> Iterator[SettingsProblem]:
    """Problems of one view. In a hive's merged view, a failing key that only the host-wide block
    sets (``inherited``) is named at that block; every other one at the hive's own."""
    if check.unusable:
        yield SettingsProblem(block, check.unusable, key=block, broken=True)
        return
    if not isinstance(instance, Mapping):
        yield SettingsProblem(block, _NOT_A_MAPPING, key=block)
        return
    failed = ""
    failures: list[_Failure] = []
    try:
        plain = _plain(instance)
        for found in check.validator.iter_errors(plain):
            for error in _narrowed(found):
                failures.extend(_failures(error, check, plain))
    except (Exception, SystemExit) as exc:  # a message may repeat a value: keep the type only
        failed = type(exc).__name__
    if failed:
        reason = f"its settings check failed while running ({failed})"
        yield SettingsProblem(block, reason, key=block, broken=True)
        return
    for failure in _without_echoes(failures):
        path = failure.path
        at = block
        if inherited is not None and not _holds(own, path) and _holds(inherited[1], path):
            at = inherited[0]
        yield SettingsProblem(
            _shown_key(at, path, check.names),
            failure.reason,
            key=_key(at, path),
            completable=failure.completable,
            awaits_keys=failure.awaits_keys,
        )


def _unique(problems: Iterable[SettingsProblem]) -> list[SettingsProblem]:
    return list({(p.key, p.reason): p for p in problems}.values())


def check_config(
    cfg: Any,
    *,
    plugin_ids: Iterable[str] | None = None,
    entry_points: EntryPoints = importlib.metadata.entry_points,
) -> list[SettingsProblem]:
    """Every problem the declared checks find in ``cfg``: the host-wide block of each configured
    third-party plugin, and the merged view of each hive that overrides it. ``plugin_ids`` limits
    which plugins are looked up. A plugin with no configured block is never looked up, and one
    with no declared check (or not installed) is accepted as opaque data."""
    blocks = configured_blocks(cfg)
    wanted = sorted(blocks if plugin_ids is None else set(plugin_ids) & blocks.keys())
    problems: list[SettingsProblem] = []
    for plugin_id in wanted:
        check = _load_check(plugin_id, entry_points)
        if check is None:
            continue
        block = f"plugins.{plugin_id}"
        host = _plugins_of(cfg).get(plugin_id)
        if host is not None:
            problems.extend(_view_problems(check, host, block=block))
        for index, entry in _hives(cfg):
            if plugin_id not in _plugins_of(entry):
                continue
            own = _plugins_of(entry)[plugin_id]
            merged = deep_merge(_mapping(host), own) if isinstance(own, Mapping) else own
            problems.extend(
                _view_problems(
                    check,
                    merged,
                    block=f"managed_repos[{index}].{block}",
                    inherited=(block, _mapping(host)),
                    own=own,
                )
            )
    return _unique(problems)


def _within(key: str, written: str) -> bool:
    return key == written or key.startswith((written + ".", written + "["))


def write_problems(
    cfg: Any,
    written: str,
    *,
    one_layer: bool = False,
    entry_points: EntryPoints = importlib.metadata.entry_points,
) -> tuple[list[SettingsProblem], list[SettingsProblem]]:
    """``(refused, noted)`` for a write of the dotted key ``written`` whose result is ``cfg``.

    Only plugins whose block the write touches are looked up. These problems refuse the write:
    one at or below the written key; and one on a parent the write goes through, below the
    plugin block, that keys not there yet could not cure (a mistyped or wrongly typed parent,
    which the write itself may create). Any other is only noted, so settings can be added one
    key at a time. An unusable check refuses every write that touches the block. ``one_layer``
    says ``cfg`` is a single layer (the fleet document), so a completable failure is only
    noted."""
    touched = {
        block: plugin_id
        for plugin_id, blocks in configured_blocks(cfg).items()
        for block in blocks
        if _within(block, written) or _within(written, block)
    }
    refused: list[SettingsProblem] = []
    noted: list[SettingsProblem] = []
    found = check_config(cfg, plugin_ids=touched.values(), entry_points=entry_points)
    for problem in found:
        on_the_way = (
            not problem.awaits_keys
            and _within(written, problem.key)
            and any(problem.key != b and _within(problem.key, b) for b in touched)
        )
        broken = problem.broken and problem.key in touched
        blocked = _within(problem.key, written) or on_the_way or broken
        blocked = blocked and not (one_layer and problem.completable)
        if _within(written, problem.key):  # part of the key the operator typed: name it
            problem = replace(problem, shown=problem.key)
        (refused if blocked else noted).append(problem)
    return refused, noted


def _signature(cfg: Any, plugin_id: str) -> str:
    """Everything ``cfg`` says about one plugin, canonically (never printed)."""
    hives = sorted(
        json.dumps(
            [
                [str(entry.get(part, "")) for part in ("provider", "org", "repo")],
                _plain(_plugins_of(entry)[plugin_id]),
            ],
            sort_keys=True,
            default=str,
        )
        for _, entry in _hives(cfg)
        if plugin_id in _plugins_of(entry)
    )
    host = _plain(_plugins_of(cfg).get(plugin_id))
    return json.dumps([host, hives], sort_keys=True, default=str)


def publication_problems(
    previous: Any,
    candidate: Any,
    *,
    entry_points: EntryPoints = importlib.metadata.entry_points,
) -> list[SettingsProblem]:
    """Problems of the plugins whose settings ``candidate`` changes relative to ``previous``.
    Unchanged settings are not judged again, so installing or upgrading a plugin on the
    publisher can never block a publication that leaves its settings alone. The documents are
    the fleet layer alone, so a completable failure is not one of them."""
    changed = [
        plugin_id
        for plugin_id in configured_blocks(candidate)
        if _signature(candidate, plugin_id) != _signature(previous, plugin_id)
    ]
    found = check_config(candidate, plugin_ids=changed, entry_points=entry_points)
    return [problem for problem in found if not problem.completable]


# ---- reading ------------------------------------------------------------------------


def read(
    cfg: Any,
    entry: Mapping[str, Any] | None,
    plugin_id: str,
    *,
    entry_points: EntryPoints = importlib.metadata.entry_points,
) -> dict[str, Any]:
    """The effective settings of ``plugin_id`` for the hive ``entry`` (``None`` = host-wide), as
    a fresh plain dict; ``{}`` when neither level configures it. When the plugin declares a
    check, the merged view must pass it, else :class:`PluginSettingsError`."""
    if not is_third_party(plugin_id):
        raise ValueError(
            "plugin_id must be a third-party plugin id (lowercase letters, digits and '-'; not "
            "the id of a built-in plugin)"
        )
    block = f"plugins.{plugin_id}"
    host = _plugins_of(cfg).get(plugin_id)
    hive = _plugins_of(entry)
    overridden = plugin_id in hive
    own = hive.get(plugin_id)
    for at, raw in ((block, host), (f"managed_repos[].{block}", own)):
        if raw is not None and not isinstance(raw, Mapping):
            raise PluginSettingsError((SettingsProblem(at, _NOT_A_MAPPING, key=at),))
    if host is None and not overridden:
        return {}
    settings = _plain(deep_merge(_mapping(host), _mapping(own)))
    check = _load_check(plugin_id, entry_points)
    if check is not None:
        problems = _unique(
            _view_problems(
                check,
                settings,
                block=f"managed_repos[].{block}" if overridden else block,
                inherited=(block, _mapping(host)) if overridden else None,
                own=_mapping(own),
            )
        )
        if problems:
            raise PluginSettingsError(tuple(problems))
    return settings


def hive_view(
    cfg: Mapping[str, Any], entry: Mapping[str, Any], parts: list[str]
) -> tuple[Mapping[str, Any], str] | None:
    """``(config view, layer)`` for reading the ``plugins...`` key ``parts`` as ``entry`` sees
    it, or ``None`` when the hive overrides no third-party plugin. No check runs."""
    overrides = {k: v for k, v in _plugins_of(entry).items() if is_third_party(k)}
    if not overrides:
        return None
    merged = deep_merge(_plugins_of(cfg), overrides)
    layer = "managed_repos[].plugins" if _holds(overrides, tuple(parts[1:])) else "config"
    return {"plugins": _plain(merged)}, layer


__all__ = (
    "ENTRY_POINT_GROUP",
    "PluginSettingsError",
    "SettingsProblem",
    "check_config",
    "configured_blocks",
    "hive_view",
    "is_third_party",
    "publication_problems",
    "read",
    "write_problems",
)
