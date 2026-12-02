"""Whether the full command tree composes the ``bh plugin <id> ...`` groups (bh-fxmuta).

Every plugin's CLI app lives in the plugin's own module, so mounting the groups imports all of
them, and that happened in every ``bh`` process whatever the command. Only ``bh plugin ...`` needs
them. The process entry (:mod:`beadhive.cli_entrypoint`) therefore calls :func:`defer` before it
imports the command tree for any other one-shot verb, and :mod:`beadhive.cli` then leaves the
plugin groups out: no plugin module is imported, no manifest is discovered for them, and the
catalog projection treats those subtrees as unavailable (the same rule that already applies to a
plugin the policy disables). A process that imports the tree without calling :func:`defer`
(tests, ``bh mcp``, ``bh host``, ``bh plugin``, help, shell completion) composes every group as
before. The plugin group is the same Typer app in the same process either way, so a plugin
command's behaviour, trust checks and environment do not change; nothing is exec'd.
"""

from __future__ import annotations

from .plugin_runtime_catalog import PLUGIN_CLI_RUNTIME_CATALOG, PLUGIN_RUNTIME_CATALOG

#: Every id that owns a ``bh plugin <id> ...`` subtree: the built-in runtime plugins, the
#: package-projected ones, and the required ``git-workspace`` dependency. Derived from the static
#: runtime catalogs (data only, no plugin import), so a new catalog entry is covered.
PLUGIN_GROUP_IDS: frozenset[str] = frozenset(
    {entry.plugin_id for entry in PLUGIN_RUNTIME_CATALOG}
    | {entry.plugin_id for entry in PLUGIN_CLI_RUNTIME_CATALOG}
    | {"git-workspace"}
)

_deferred = False


def defer() -> None:
    """Leave the plugin groups out of the command tree this process composes."""
    global _deferred
    _deferred = True


def deferred() -> bool:
    return _deferred


def verb_needs_plugin_groups(verb: str) -> bool:
    """Whether the invoked top-level *verb* (``""`` for none) may touch a plugin group."""
    return verb in {"", "plugin"}
