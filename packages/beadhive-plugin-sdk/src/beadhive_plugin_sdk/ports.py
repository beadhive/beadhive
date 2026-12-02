"""A capability port's wire description, shared by the host's proxy and the SDK's server.

Stdlib only. :class:`PortSpec` is the one description of a port major whose payloads cross
bh-plugin/1 ``capability/call``: the published payload schema is generated from it, the product
host builds its typed proxy from it, and :class:`~beadhive_plugin_sdk.server.ServedPort` serves a
provider from it, so the three cannot disagree.

``refinements`` add JSON Schema keywords to a named payload definition for a rule the dataclass
cannot carry. A server that cannot evaluate a keyword must not pretend to, so :func:`refine`
supports a small, closed subset and :func:`check_refinements` refuses a port that uses more.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from beadhive_plugin_sdk.wire import WireValueError

__all__ = ["PortSpec", "check_refinements", "refine"]


@dataclass(frozen=True)
class PortSpec:
    """One capability port major that crosses bh-plugin/1 ``capability/call``.

    ``protocol`` is the port ``Protocol``; ``bindings`` binds its type variables to the
    concrete frozen dataclasses; ``attributes`` is the dataclass of the constant port attributes
    reported by ``initialize``; ``errors`` the typed port errors. ``refinements`` adds JSON
    Schema keywords to a named payload definition.
    """

    capability: str
    api_version: int
    protocol: type
    bindings: Mapping[Any, type]
    attributes: type
    errors: tuple[type[BaseException], ...]
    refinements: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def ref(self) -> str:
        return f"{self.capability}@{self.api_version}"


# The keywords :func:`refine` evaluates. Annotations such as ``description`` are ignored.
_ANNOTATIONS = frozenset({"description", "title", "$comment", "examples"})
_EVALUATED = frozenset(
    {"if", "then", "else", "required", "properties", "type", "minLength", "const"}
)
_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "string": (str,),
    "array": (list,),
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "null": (type(None),),
}


def check_refinements(port: PortSpec) -> None:
    """Refuse a port whose refinements use a keyword this SDK would silently not enforce."""
    for name, keywords in port.refinements.items():
        _check_keywords(f"{port.ref} refinement {name!r}", keywords)


def _check_keywords(where: str, keywords: Mapping[str, Any]) -> None:
    unsupported = sorted(set(keywords) - _EVALUATED - _ANNOTATIONS)
    if unsupported:
        raise TypeError(f"{where}: the SDK does not enforce {unsupported}")
    for key in ("if", "then", "else"):
        if key in keywords:
            _check_keywords(f"{where}.{key}", keywords[key])
    for member, schema in (keywords.get("properties") or {}).items():
        _check_keywords(f"{where}.properties.{member}", schema)


def _matches(value: Any, keywords: Mapping[str, Any]) -> bool:
    return _problem(value, keywords, "") is None


def _problem(value: Any, keywords: Mapping[str, Any], where: str) -> str | None:
    """Why ``value`` fails ``keywords`` (naming the member), or ``None`` when it holds."""
    kind = keywords.get("type")
    if kind is not None:
        accepted = _TYPES[kind]
        if isinstance(value, bool) and kind in ("integer", "number"):
            return f"{where or 'value'}: expected {kind}"
        if not isinstance(value, accepted):
            return f"{where or 'value'}: expected {kind}"
    if "const" in keywords and value != keywords["const"]:
        return f"{where or 'value'}: must be {keywords['const']!r}"
    if "minLength" in keywords and isinstance(value, str) and len(value) < keywords["minLength"]:
        return f"{where or 'value'}: must have at least {keywords['minLength']} characters"
    if isinstance(value, Mapping):
        for member in keywords.get("required", ()):
            if member not in value:
                return f"{where + '.' if where else ''}{member}: required"
        for member, schema in (keywords.get("properties") or {}).items():
            if member in value:
                found = _problem(value[member], schema, f"{where + '.' if where else ''}{member}")
                if found is not None:
                    return found
    if "if" in keywords:
        branch = "then" if _matches(value, keywords["if"]) else "else"
        if branch in keywords:
            return _problem(value, keywords[branch], where)
    return None


def refine(raw: Any, keywords: Mapping[str, Any], where: str, definition: str) -> None:
    """Refuse ``raw`` (a wire value of payload ``definition``) the refinement does not hold for.

    The refusal is a :class:`~beadhive_plugin_sdk.wire.WireValueError`, so it crosses as -32602
    naming the failing member, and it is raised before any provider code runs.
    """
    problem = _problem(raw, keywords, where)
    if problem is not None:
        rule = keywords.get("description", "")
        raise WireValueError(f"{problem} ({definition}{': ' + rule if rule else ''})")
