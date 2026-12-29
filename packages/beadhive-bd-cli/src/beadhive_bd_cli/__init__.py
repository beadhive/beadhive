"""The ``bd`` CLI argv routes behind Beadhive's :mod:`beadhive_core` ports (bh-o3xuf).

A **library package** (``docs/design/package-class-library-vs-plugin-adr.md``): no
``plugin.json``, and it never imports the root ``beadhive`` distribution. It holds every ``bd``
argv route the API-first cutover left in the shell:

* the **CLI-compatibility** routes of the migrated cohorts — :class:`CliIssues`,
  :class:`CliMoleculeFiler`, and the read routes in :mod:`beadhive_bd_cli.reads` (``show``,
  ``children``, ``child_rows``, ``ready``) — which the shell selects only when no capable Beads
  session opens and the hive's ``work.beads.route`` allows the ``bd`` route;
* the operations Beads 1.3 has **no API for** at all, always served over ``bd``:
  :class:`CliLeases`, :class:`CliStateReads`, :class:`CliStateOperations`,
  :class:`CliStateLabels`, :class:`CliGateOperations`, :class:`CliPlanningGates`, and every
  ``beadhive_core.COORDINATION_OPERATIONS`` gate / merge-slot / heartbeat / reclaim wrapper in
  :mod:`beadhive_bd_cli.coordination`.

Every route runs through the caller's :class:`BdTransport`; the shell resolves this package lazily
by name (``beadhive.bd_cli``) and supplies its own ``bd`` invocation seam as the transport.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

# Every name below is imported when first asked for (bh-lx768n): ``lifecycle``, ``planning`` and
# ``routes`` bring in ``beadhive_core`` and with it the generated ``bd serve`` models, which a
# caller of the gate or read routes does not need.
if TYPE_CHECKING:
    from . import coordination, reads
    from .lifecycle import CliIssues, CliLeases, CliStateReads
    from .planning import KICKOFF_REASON, RELEASE_HOLD_MARKER, CliMoleculeFiler, CliPlanningGates
    from .review import CliGateOperations, CliReviewSession, CliStateLabels, CliStateOperations
    from .routes import CliRoutes, github_pull_only_argv, github_repull_argv, public_snapshot_argv
    from .transport import (
        BdResult,
        BdTransport,
        SubprocessBd,
        err_line,
        names_bead,
        parse_json_tail,
    )

_SUBMODULES = ("coordination", "reads")
_EXPORTS = {
    name: module
    for module, names in {
        "lifecycle": ("CliIssues", "CliLeases", "CliStateReads"),
        "planning": (
            "KICKOFF_REASON",
            "RELEASE_HOLD_MARKER",
            "CliMoleculeFiler",
            "CliPlanningGates",
        ),
        "review": (
            "CliGateOperations",
            "CliReviewSession",
            "CliStateLabels",
            "CliStateOperations",
        ),
        "routes": (
            "CliRoutes",
            "github_pull_only_argv",
            "github_repull_argv",
            "public_snapshot_argv",
        ),
        "transport": (
            "BdResult",
            "BdTransport",
            "SubprocessBd",
            "err_line",
            "names_bead",
            "parse_json_tail",
        ),
    }.items()
    for name in names
}


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        return importlib.import_module(f".{name}", __name__)
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{_EXPORTS[name]}", __name__), name)
    globals()[name] = value
    return value


DISTRIBUTION = "beadhive-bd-cli"

__all__ = [
    "DISTRIBUTION",
    "KICKOFF_REASON",
    "RELEASE_HOLD_MARKER",
    "BdResult",
    "BdTransport",
    "CliGateOperations",
    "CliIssues",
    "CliLeases",
    "CliMoleculeFiler",
    "CliPlanningGates",
    "CliReviewSession",
    "CliRoutes",
    "CliStateLabels",
    "CliStateOperations",
    "CliStateReads",
    "SubprocessBd",
    "coordination",
    "err_line",
    "github_pull_only_argv",
    "github_repull_argv",
    "names_bead",
    "parse_json_tail",
    "public_snapshot_argv",
    "reads",
]
