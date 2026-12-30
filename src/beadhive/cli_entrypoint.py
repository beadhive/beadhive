"""Import-lazy process entry for the ``bh`` command.

Keep process-only decisions here, ahead of the compatibility CLI's intentionally broad command
tree.  In particular, Click's eager root version option does not need that tree to answer.
"""

from __future__ import annotations

import importlib.metadata
import os
import sys

from . import phase_timings as _phase_timings  # noqa: F401 - marks the entry (bh-17g6b)
from .kernel import startup_gc


def _requests_root_version(argv: list[str]) -> bool:
    """Whether *argv* selects the eager root version option before a subcommand."""

    for argument in argv:
        if argument in {"--version", "-V"}:
            return True
        if argument == "--":
            return False
        if not argument.startswith("-"):
            return False
    return False


def _root_version_json(argv: list[str]) -> bool:
    """Whether the root options before the first subcommand include ``--json`` / ``-j``."""

    for argument in argv:
        if argument in {"--json", "-j"}:
            return True
        if argument == "--" or not argument.startswith("-"):
            return False
    return False


def _print_root_version(argv: list[str]) -> None:
    """``bh --version``: the package version; with ``--json``, the release channel too.

    The JSON form carries the release-channels ADR Decision 3 stamp (bh-6wfosk.3), which is how
    `scripts/check-channel-toolchain.py --verify-bh` proves a channel bundle's stamp. The native
    `bh` answers the bare form itself and hands this one to the payload.
    """

    version = importlib.metadata.version("beadhive")
    if not _root_version_json(argv):
        print(version)
        return
    import json

    from .install_plane import release_channel

    print(json.dumps({"version": version, **release_channel()}, indent=2))


_WORKTREE_GROUPS = frozenset({"worktree", "wt"})

#: Verbs that run for the life of a service: never under the per-invocation config memo (the
#: same set as ``cli._LONG_LIVED_VERBS``, kept here so the memo can start before that import).
_LONG_LIVED_VERBS = frozenset({"host", "mcp"})

#: Root options that consume the next argument (``bh --hive <h> <verb> ...``).
_ROOT_VALUE_OPTIONS = frozenset({"--hive"})


def _invoked_verb(argv: list[str]) -> str:
    """The subcommand *argv* selects, skipping the root options; ``""`` when there is none."""

    skip = False
    for argument in argv:
        if skip:
            skip = False
            continue
        if argument == "--":
            return ""
        if argument in _ROOT_VALUE_OPTIONS:
            skip = True
            continue
        if not argument.startswith("-"):
            return argument
    return ""


def _completing() -> bool:
    """Whether Click's shell completion drives this process (``_BH_COMPLETE`` and kin)."""
    return any(key.startswith("_") and key.endswith("_COMPLETE") for key in os.environ)


LOCAL_RECLAIM_VERB = "local-reclaim"

#: The hidden root token of :func:`beadhive.config_refresh.run_refresh`.
_CONFIG_REFRESH_VERB = "_config-refresh"


def _local_reclaim_argv(argv: list[str]) -> list[str] | None:
    """The verb's own argv when *argv* selects ``worktree local-reclaim`` (bh-o01m6).

    That verb must run — ``--help`` included — while HQ SQL / runtime config is unavailable, so
    it is selected here from raw argv, before the CLI tree (and its config-reading root callback)
    is imported at all."""

    if len(argv) >= 2 and argv[0] in _WORKTREE_GROUPS and argv[1] == LOCAL_RECLAIM_VERB:
        return argv[2:]
    return None


def _full_tree():
    """:mod:`beadhive.cli`, whose import loads the configuration: when HQ cannot be read, one
    line and exit 1 as for any other command's failure, not a traceback (bh-h1gt9d)."""
    try:
        from . import cli
    except Exception as exc:
        from .hq_sql_config import SqlConfigUnavailable

        if not isinstance(exc, SqlConfigUnavailable):
            raise
        from . import cli_root

        cli_root.run_startup_failure(exc)
    return cli


def main() -> None:
    """Run the cheap eager paths or lazily compose the full command tree."""

    if _requests_root_version(sys.argv[1:]):
        _print_root_version(sys.argv[1:])
        return
    if sys.argv[1:2] == ["_service"]:
        # A generated service unit runs its in-tree module through the stable `bh` entry
        # point (bh-3n5p1h, service_launcher): no command tree, no config memo.
        from .service_launcher import run_service

        startup_gc.cancel()
        raise SystemExit(run_service(sys.argv[2:]))
    if sys.argv[1:] == [_CONFIG_REFRESH_VERB]:
        # The host daemon's refresh of the cross-process config entry (bh-73lptm): like
        # `_service`, selected from raw argv, so it is not a `bh` leaf and no help names it.
        from .config_refresh import run_refresh

        raise SystemExit(run_refresh(main))
    local_reclaim = _local_reclaim_argv(sys.argv[1:])
    if local_reclaim is not None:
        from .worktree_local_reclaim import main as local_reclaim_main

        startup_gc.resume()
        raise SystemExit(local_reclaim_main(local_reclaim))

    argv = sys.argv[1:]
    if (
        len(argv) >= 3
        and argv[0] in _WORKTREE_GROUPS
        and argv[1] in {"status", "prune"}
        and "--local-safe" in argv[2:]
    ):
        from .worktree_local_reclaim import main as local_reclaim_main

        args = [arg for arg in argv[2:] if arg != "--local-safe"]
        if argv[1] == "status":
            args.append("--dry-run")
        startup_gc.resume()
        raise SystemExit(local_reclaim_main(args, mode=argv[1]))

    if not _completing() and not {"--help", "-h", "--dry-run"} & set(argv):
        # A command whose CLI root will count its startup diagnostics: the only process that
        # may write the cross-process config entry a native reader answers from (bh-hoxky7.4).
        from . import config_store

        config_store.declare_startup_writer()

    if _invoked_verb(argv) in _LONG_LIVED_VERBS:
        startup_gc.cancel()
        _full_tree().main()
        return
    # A one-shot verb resolves the effective config once (bh-pc9rf), from the first read on:
    # importing the command tree already loads it (logging), before ``cli._root`` runs.
    from . import config_store

    with config_store.process_load_memo():
        # The external-report verbs (bh-lwz8a), `bh bd <verb>` (bh-zlsng) and every other
        # `bh work <verb>` leaf (bh-bpi6ws) import only their own path: a single outbox send or
        # bead read paid for the whole command tree. Shell completion walks the full tree.
        if not _completing():
            from . import cli_fastpath

            fast = cli_fastpath.app_for(argv)
            if fast is not None:
                from . import cli_root

                try:
                    cli_fastpath.prepare(argv)  # bd write / work leaf: the full tree's reads
                except Exception as exc:
                    from .hq_sql_config import SqlConfigUnavailable

                    if not isinstance(exc, SqlConfigUnavailable):
                        raise
                    # `config get` still answers from the host document; the rest stop here.
                    if not cli_fastpath.selects_config_get(argv):
                        cli_root.run_startup_failure(exc)
                cli_root.run(fast)
                return
        from . import cli_plugin_mounts

        if not _completing() and not cli_plugin_mounts.verb_needs_plugin_groups(
            _invoked_verb(argv)
        ):
            cli_plugin_mounts.defer()  # no plugin module is imported for a non-plugin verb
        _full_tree().main()
