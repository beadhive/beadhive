"""Import-lazy command trees: external-report verbs (bh-lwz8a), ``bh bd`` (bh-zlsng), ``bh work``.

``bh work outbox <verb>``, ``bh work thread <verb>`` and ``bh work labels <verb>`` run once per
operator step, and a single ``outbox send`` used to spend about 2.5 s importing the whole command
tree (doctor, host, backfill, plan, ...) before any work. For those leaves the entry point mounts
this tree instead: the same root callback and process boundary (:mod:`beadhive.cli_root`) and the
same catalog-projected leaves (:mod:`beadhive.work_intake_cli`, the handlers ``bh work`` itself
projects), and nothing else. Help, shell completion and every other verb, including these groups'
own ``--help``, keep going through :mod:`beadhive.cli`.

``bh bd <verb> ...`` gets the same treatment: a tree holding the root callback and the one ``bd``
command (:mod:`beadhive.bd_passthrough_cli`, the handler the full tree registers too), rebound
from its catalog declaration. Every guard, the hive routing, the timeouts and the exit codes live
in that shared handler and :func:`beadhive.bd.passthrough`; this module only decides, from raw
argv, whether the invocation is one it positively recognises (:func:`selects_bd`). Anything else
(a root option, help, ``--``, a flag bd does not declare globally, a verb outside
:func:`bd_verbs`) composes the full tree, which applies the same handler.

Every other ``bh work <verb> ...`` leaf (bh-bpi6ws, :func:`selects_work`) mounts
:data:`beadhive.work.app` under the same root callback: the very group object the full tree mounts,
already projected from the catalog by :mod:`beadhive.work`, so no ``bh work`` invocation imports
the host, doctor, alerts, plan, backfill or plugin command modules it never runs. Before the leaf
runs, :func:`prepare` makes the startup config reads the full tree makes while it imports (logging,
then the strict snapshot), so a host whose config the full tree refuses is refused the same way.
Group help (``bh work --help``, ``bh work triage --help``), a root option in front, and shell
completion still compose the full tree.

``bh hive list`` (bh-d7nh7b), ``bh hive status`` and ``bh config get`` (bh-jll5jw) each mount their
one command (:mod:`beadhive.hive_list_cli`, :mod:`beadhive.hive_status_cli`,
:mod:`beadhive.config_get_cli`, registered on the full tree too) under the same root callback, after
the same :func:`prepare` reads. Their ``--help`` and every other verb of those groups compose the
full tree.

``bh work show`` (bh-1a2rcn) likewise mounts its one command, from :mod:`beadhive.work_show`
without the rest of :mod:`beadhive.work`; its ``--help`` keeps the ``work`` tree.
"""

from __future__ import annotations

import functools
from collections.abc import Sequence

import typer

#: The nested ``work`` groups this tree carries.
GROUPS = frozenset({"outbox", "thread", "labels"})


def selects(argv: Sequence[str]) -> bool:
    """Whether *argv* (without the program name) is cheaply recognisable as one of the groups'
    leaves: ``work <group> <verb> ...`` with no root option in front. The verb itself is checked
    against the catalog by :func:`app_for`."""
    return (
        len(argv) >= 3 and argv[0] == "work" and argv[1] in GROUPS and not argv[2].startswith("-")
    )


def _operations():
    from .kernel.operations import operations

    return tuple(
        spec
        for spec in operations()
        if (cli := spec.surfaces.get("cli")) is not None
        and len(parts := cli["path"].split()) == 3
        and parts[0] == "work"
        and parts[1] in GROUPS
    )


def leaf_paths() -> frozenset[str]:
    """Every ``work <group> <verb>`` path this tree serves, from the operation catalog."""
    return frozenset(spec.surfaces["cli"]["path"] for spec in _operations())


def build_app() -> typer.Typer:
    """The root Typer app holding only ``work outbox``, ``work thread`` and ``work labels``."""
    from . import cli_root, work_intake_cli
    from .cli_projection import project_cli_group

    app = typer.Typer(no_args_is_help=True, help="Workspace CLI.")
    app.callback()(cli_root._root)
    work_app = typer.Typer(
        no_args_is_help=True, help="Drive a bead assigned→merged (integration plane)."
    )
    project_cli_group(
        work_app,
        "work",
        work_intake_cli.CLI_HANDLERS,
        operation_specs=_operations(),
        group_help=work_intake_cli.GROUP_HELP,
    )
    app.add_typer(work_app, name="work")
    return app


# ---- bh bd ------------------------------------------------------------------------------------

BD = "bd"

#: Tokens after ``bd`` that send the invocation to the full tree: help (the root callback treats
#: it as informational) and an end-of-options marker.
_BD_FULL_TREE_TOKENS = frozenset({"--help", "-h", "--"})

#: bd verbs the fast path recognises besides :data:`beadhive.guard.BD_READ_VERBS`: the writes
#: agents run through ``bh bd``, including every verb the passthrough handles specially
#: (``create`` / ``import`` labelling, ``dolt push|pull`` timeouts, ``mol`` cleanup and
#: ``github`` publish refusals). This list only routes: a verb missing from it is still guarded,
#: by the same handler, on the full tree.
_BD_WRITE_VERBS = frozenset(
    {
        "assign",
        "close",
        "comment",
        "create",
        "defer",
        "delete",
        "dolt",
        "gate",
        "github",
        "heartbeat",
        "import",
        "label",
        "merge-slot",
        "mol",
        "note",
        "priority",
        "reopen",
        "set-state",
        "tag",
        "unclaim",
        "undefer",
        "update",
    }
)

#: bd verbs that stay on the full tree even though bd has them: help and shell completion.
_BD_FULL_TREE_VERBS = frozenset({"help", "completion", "__complete", "__completeNoDesc"})


def bd_verbs() -> frozenset[str]:
    """The bd subcommands whose ``bh bd`` invocations the fast path carries."""
    from . import guard

    return (guard.BD_READ_VERBS | _BD_WRITE_VERBS) - _BD_FULL_TREE_VERBS


def selects_bd(argv: Sequence[str]) -> bool:
    """Whether *argv* (without the program name) is ``bd <verb> ...`` with no root option in
    front, no help or ``--`` token anywhere, and a verb — found by the guard's own bd-argv
    parser, :func:`beadhive.guard.bd_verb` — in :func:`bd_verbs`. A flag before the verb that is
    not one of bd's global flags parses as :data:`beadhive.guard.UNPARSED_VERB` and so declines."""
    if len(argv) < 2 or argv[0] != BD:
        return False
    rest = [str(token) for token in argv[1:]]
    if any(token in _BD_FULL_TREE_TOKENS or token.startswith("--help=") for token in rest):
        return False
    from . import guard

    return guard.bd_verb(rest) in bd_verbs()


def bd_is_read(argv: Sequence[str]) -> bool:
    """Whether the guard classes ``bd <args>`` as a plain read: a read verb that
    :func:`beadhive.guard.is_bd_write` does not turn into a write, no break-glass form and no
    intake create. Everything else counts as a write here."""
    from . import guard

    rest = [str(token) for token in argv[1:]]
    return (
        guard.bd_verb(rest) in guard.BD_READ_VERBS
        and not guard.is_bd_write(rest)
        and not guard.break_glass_form(rest)
        and not guard.is_intake_create(rest)
    )


def prepare(argv: Sequence[str]) -> None:
    """Before a fast-path ``bd`` WRITE or ``work`` leaf runs, make the config reads the full tree
    makes while it imports, in the same order and outside the hive-local scope: logging (best
    effort), then :func:`beadhive.cli_root.strict_config_snapshot`, which raises when the
    effective config cannot be loaded. A write therefore needs every config read the full tree
    would need before bd can run: the startup read here and the guard's own read later, since the
    hive-local reads inside the command do not reuse this one (bh-zlsng review). A bd read skips
    this; a ``work`` leaf never does, read or write (bh-bpi6ws), nor does ``hive list``,
    ``hive status`` or ``config get``."""
    reads_config = (
        selects_work(argv)
        or selects_hive_list(argv)
        or selects_hive_status(argv)
        or selects_config_get(argv)
    )
    if not reads_config and (not selects_bd(argv) or bd_is_read(argv)):
        return
    from . import cli_root, log

    log.ensure_configured()
    cli_root.strict_config_snapshot()


def build_bd_app() -> typer.Typer:
    """The root Typer app holding only ``bd``, bound exactly as the full tree binds it."""
    from . import bd_passthrough_cli, cli_root
    from .adapters.cli.tree import project_cli_leaf

    app = typer.Typer(no_args_is_help=True, help="Workspace CLI.")
    app.callback()(cli_root._root)
    bd_passthrough_cli.register(app)
    project_cli_leaf(app, BD)
    return app


# ---- one command of a group: bh hive list / hive status / config get -----------------------------

HIVE = "hive"
CONFIG = "config"


def _selects_leaf(argv: Sequence[str], group: str, name: str) -> bool:
    """Whether *argv* (without the program name) is ``<group> <name> ...``, with no root option in
    front. Help keeps the full tree."""
    return tuple(argv[:2]) == (group, name) and not {"--help", "-h"} & set(argv)


def selects_hive_list(argv: Sequence[str]) -> bool:
    return _selects_leaf(argv, HIVE, "list")


def selects_hive_status(argv: Sequence[str]) -> bool:
    return _selects_leaf(argv, HIVE, "status")


def selects_config_get(argv: Sequence[str]) -> bool:
    return _selects_leaf(argv, CONFIG, "get")


def selects_work_show(argv: Sequence[str]) -> bool:
    """A leaf of ``work`` with its own tree (bh-1a2rcn): it needs no other ``work`` module."""
    return _selects_leaf(argv, "work", "show")


def _leaf_app(group: str, group_help: str, command) -> typer.Typer:
    """The root Typer app holding only *group* with the one command of *command* (a ``*_cli``
    module with ``NAME`` and ``register``), bound as the full tree binds it."""
    from . import cli_root
    from .adapters.cli.tree import project_cli_leaf

    app = typer.Typer(no_args_is_help=True, help="Workspace CLI.")
    app.callback()(cli_root._root)
    # no completion options: on its own the one-command group reads as a root command
    group_app = typer.Typer(add_completion=False, no_args_is_help=True, help=group_help)
    command.register(group_app)
    project_cli_leaf(group_app, f"{group} {command.NAME}")
    app.add_typer(group_app, name=group)
    return app


def build_hive_list_app() -> typer.Typer:
    from . import hive_list_cli

    return _leaf_app(HIVE, "Onboard repos as beads hives.", hive_list_cli)


def build_hive_status_app() -> typer.Typer:
    from . import hive_status_cli

    return _leaf_app(HIVE, "Onboard repos as beads hives.", hive_status_cli)


def build_config_get_app() -> typer.Typer:
    from . import config_get_cli
    from .config_consumer_ports import config_read_settings as config

    return _leaf_app(CONFIG, f"{config.BINARY_ALIAS} config.", config_get_cli)


# ---- bh work <verb> ---------------------------------------------------------------------------

WORK = "work"


@functools.cache
def work_leaf_paths() -> frozenset[str]:
    """Every ``work ...`` leaf path in the operation catalog (``work issue``, ``work triage
    apply``, ...), the inventory :mod:`beadhive.work` projects onto its group. Cached: the
    catalog is fixed for the life of a process and :func:`operations` copies it per call."""
    from .kernel.operations import operations

    return frozenset(
        path
        for spec in operations()
        if (cli := spec.surfaces.get("cli")) is not None
        and (path := cli["path"]).split()[0] == WORK
    )


def selects_work(argv: Sequence[str]) -> bool:
    """Whether *argv* (without the program name) starts with a catalog ``work`` leaf path, with no
    root option in front. What follows the leaf is the leaf's own business, ``--help`` included:
    the leaf renders the same help on either tree. A group (``work``, ``work triage``) does not
    select it, and neither does a :data:`GROUPS` leaf: those keep their own, smaller tree."""
    if len(argv) < 2 or argv[0] != WORK or argv[1].startswith("-") or argv[1] in GROUPS:
        return False
    leaves = work_leaf_paths()
    return " ".join(argv[:2]) in leaves or " ".join(argv[:3]) in leaves


def build_work_app() -> typer.Typer:
    """The root Typer app holding only the ``work`` group, mounted as the full tree mounts it."""
    from . import cli_root, work
    from .adapters.cli.declarations import parent_declarations

    (declaration,) = (row for row in parent_declarations() if row.path == WORK)
    app = typer.Typer(no_args_is_help=True, help="Workspace CLI.")
    app.callback()(cli_root._root)
    app.add_typer(
        work.app,
        name=WORK,
        hidden=declaration.declared_hidden,
        rich_help_panel=declaration.panel,
    )
    return app


def build_work_show_app() -> typer.Typer:
    """The root Typer app holding only ``work show``, registered as :mod:`beadhive.work` does."""
    from . import cli_projection, cli_root, work_show
    from .adapters.cli.declarations import parent_declarations

    (declaration,) = (row for row in parent_declarations() if row.path == WORK)
    app = typer.Typer(no_args_is_help=True, help="Workspace CLI.")
    app.callback()(cli_root._root)
    group_app = typer.Typer(add_completion=False, no_args_is_help=True)
    cli_projection.project_cli_operation(
        group_app,
        "work.show",
        cli_projection.bind_handler(work_show.show, **work_show.CLI_ALIASES),
    )
    app.add_typer(
        group_app,
        name=WORK,
        hidden=declaration.declared_hidden,
        rich_help_panel=declaration.panel,
    )
    return app


def app_for(argv: Sequence[str]) -> typer.Typer | None:
    """The fast-path app when *argv* selects one of its leaves, else ``None`` (full tree)."""
    if selects_bd(argv):
        return build_bd_app()
    if selects(argv) and " ".join(argv[:3]) in leaf_paths():
        return build_app()
    if selects_work_show(argv):
        return build_work_show_app()
    if selects_work(argv):
        return build_work_app()
    if selects_hive_list(argv):
        return build_hive_list_app()
    if selects_hive_status(argv):
        return build_hive_status_app()
    if selects_config_get(argv):
        return build_config_get_app()
    return None
