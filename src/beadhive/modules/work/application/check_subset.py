"""The check-phase subset of a key whose full run is remote at submit (bh-xx29pj).

When ``work.validation_routing`` sends a key to a remote entry for submit, ``bh work check``
need not run the whole key locally: the full command runs at submit, before review and merge.
A hive opts a key in by defining the recipe ``<recipe_prefix><key>`` (default
``check-subset-<key>``) in its justfile; the recipe takes the check's measuring base revision
and chooses what to run from the change itself (this repository's rust recipe runs fmt, clippy,
the unit tests and only the parity binaries the change touches, ``scripts/rust-check-subset.py``).

:func:`plan` decides, for each key the check must run, whether the subset replaces the key's
command. Every doubt runs the full key, never less:

* only at phase ``check``; every other phase is unchanged;
* only when the candidate's justfile defines the recipe (a hive without it sees nothing new);
* not when ``work.gate.check_subset.enabled`` is false (per hive over global, default true);
* not under ``work.gate.model: legacy``, where routing does not apply;
* not when the ``submit`` profile does not require the key: then nothing runs it in full later;
* not when the routing entry submit's router tries first for the key is not remote (a local
  entry comes first, no entry takes it, or routing is off): then submit runs it locally too, and
  check runs it in full as before.

The subset command is not the key's command, so its verdict is recorded under its own command
hash: it never satisfies the key's exact-tree reuse at submit, which runs the full key.

Pure: the caller resolves the settings and passes the remote and recipe lookups; nothing here
reads config or a file, runs a process or imports routing code.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass

from beadhive.modules.config.contracts import GATE_CHECK_SUBSET_RECIPE_PREFIX

from ..domain.impact import AttestKey

__all__ = [
    "CHECK_PHASE",
    "SECTION",
    "SUBMIT_PHASE",
    "Decision",
    "Settings",
    "apply",
    "justfile_defines",
    "lines",
    "plan",
    "recipe_prefix",
]

CHECK_PHASE = "check"
#: The phase whose run the subset defers to: the full key must run there.
SUBMIT_PHASE = "submit"
SECTION = "work.gate.check_subset"
_PREFIX = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True)
class Settings:
    """The resolved inputs of :func:`plan`: ``work.gate.check_subset`` (``enabled``,
    ``recipe_prefix``), whether ``work.gate.model`` is ``keys``, and the ``submit`` profile's
    key names (``None``: every key)."""

    enabled: bool = True
    recipe_prefix: str = GATE_CHECK_SUBSET_RECIPE_PREFIX
    keys_model: bool = True
    submit_keys: Collection[str] | None = None


def recipe_prefix(value: object) -> str:
    """A configured prefix, or the default when it is not a recipe-name prefix (the schema
    refuses such a value at load; this only keeps a raw layer from widening anything)."""
    if isinstance(value, str) and _PREFIX.fullmatch(value):
        return value
    return GATE_CHECK_SUBSET_RECIPE_PREFIX


@dataclass(frozen=True)
class Decision:
    """One key's check-phase placement: ``cmd`` is the subset command, or ``None`` for the full
    key; ``reason`` is why, for the line check prints."""

    key: str
    cmd: str | None
    reason: str

    @property
    def subset(self) -> bool:
        return self.cmd is not None


def plan(
    settings: Settings,
    *,
    phase: str | None,
    keys: Iterable[AttestKey],
    base_rev: str,
    has_recipe: Callable[[str], bool],
    remote_for: Callable[[str], tuple[str | None, str]],
) -> dict[str, Decision]:
    """Each key's :class:`Decision`, for the keys whose candidate defines a subset recipe.

    ``has_recipe(name)`` answers whether the candidate's justfile defines recipe ``name``.
    ``remote_for(key)`` is ``(entry name, "")`` when the entry submit's router tries first for
    ``key`` is remote, else ``(None, why)``. A key absent from the answer runs as it always did."""
    if phase != CHECK_PHASE:
        return {}
    decisions: dict[str, Decision] = {}
    for key in keys:
        recipe = f"{settings.recipe_prefix}{key.name}"
        if not has_recipe(recipe):
            continue
        if not settings.enabled:
            why = f"{SECTION}.enabled is false"
        elif not settings.keys_model:
            why = "routing applies to work.gate.model: keys only"
        elif not base_rev:
            why = "no measuring base to select from"
        elif settings.submit_keys is not None and key.name not in settings.submit_keys:
            why = f"the submit profile does not require {key.name}, so nothing runs it later"
        else:
            backend, why = remote_for(key.name)
            if backend is not None:
                decisions[key.name] = Decision(
                    key.name,
                    f"just {recipe} {base_rev}",
                    f"{key.name} routes to {backend} at submit, where its full command runs "
                    f"before review and merge",
                )
                continue
        decisions[key.name] = Decision(key.name, None, why)
    return decisions


def apply(by_name: Mapping[str, AttestKey], decisions: Mapping[str, Decision]) -> dict:
    """``by_name`` with each subset key's command replaced by its subset command."""
    replaced = dict(by_name)
    for name, decision in decisions.items():
        if decision.cmd is not None and name in replaced:
            replaced[name] = dataclasses.replace(replaced[name], cmd=decision.cmd)
    return replaced


def lines(decisions: Mapping[str, Decision], full_cmd: Mapping[str, str]) -> list[str]:
    """What check prints: which keys run their subset and which their full command, and why."""
    out = []
    for name, decision in decisions.items():
        if decision.subset:
            out.append(
                f"  · {name}: check subset `{decision.cmd}` instead of `{full_cmd.get(name, '')}`"
                f" ({decision.reason}; {SECTION}.enabled: false runs the full key here)"
            )
        else:
            out.append(f"  · {name}: full key at check ({decision.reason})")
    return out


_RECIPE_HEADER = r"^@?{name}(?:[ \t][^\n:]*)?:(?!=)"


def justfile_defines(text: str | None, recipe: str) -> bool:
    """Whether justfile ``text`` declares recipe ``recipe`` (a header line ``recipe [args]:``)."""
    if not text:
        return False
    return re.search(_RECIPE_HEADER.format(name=re.escape(recipe)), text, re.MULTILINE) is not None
