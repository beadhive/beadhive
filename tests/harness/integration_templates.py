"""Integration-lane templates that are built once, not once per module visit (bh-tx6h9q).

LPT packing (``harness.duration_order``) interleaves modules on every xdist worker, and pytest
tears a module-scoped fixture down each time a worker moves to another module. The expensive
module fixtures of the integration lane were therefore rebuilt over and over (spike bh-dbq2fi,
E6: ~494 worker-seconds). Each one here is acquired by a SESSION-scoped fixture in its consuming
modules and is built once:

* :func:`intake_store_template` -- the initialised intake store (``git init`` + ``bd init
  --server`` with the intake scope's operational prefix) that the six ``test_intake_*_int``
  modules used to build separately. Built ONCE PER RUN across workers and sealed (its server
  stopped, its run-time files dropped: :func:`harness.server_store.server_template`); every test
  copies it (copy-on-acquire) and never writes into it. A server-mode store since bh-9u3pu8, so
  a copy runs its own ``dolt sql-server`` and, through :func:`intake_report_store`, its bead CRUD
  takes the Beads API route over the copy's own disposable ``bd serve``.
* :func:`shared_bd_hive` -- the real-``bd`` conformance store (:class:`BdHive`, server mode) that
  ``test_runtime_conformance`` and ``test_seat_manager_conformance`` share. Built ONCE PER WORKER
  (:func:`harness.shared_build.once_per_worker`): it is a live store with a running sql-server,
  so it cannot be shared across processes. It is shared, not copied, exactly as it was within a
  module before: every conformance case creates its own bead and reads only that bead and its
  own gate. It carries its own disposable ``bd serve`` (:class:`harness.bd_serve.ApiBdHive`,
  bh-1q9kbi), started with it and stopped by pid at its close, so the hive's own bead CRUD takes
  the Beads API route; the gate stays ``bd``.

The signed-HQ ``_prepared_hqs`` pool lives with its builder in ``test_hq_authority_backend``.
"""

from __future__ import annotations

from pathlib import Path

#: ``harness.shared_build`` name of the run-wide intake store template.
INTAKE_TEMPLATE = "intake-store-template"
#: ``harness.shared_build.once_per_worker`` key of the shared conformance ``BdHive``.
BD_HIVE = "conformance-bd-hive"


def _build_intake_store(root: Path) -> None:
    from beadhive.testing.intake import SCOPE
    from harness.server_store import init_server
    from harness.world import git

    git("init", "-q", "-b", "main", cwd=root)
    init_server(root, SCOPE.operational_prefix)


def intake_store_template(tmp_path_factory) -> Path:
    """The run-wide initialised, sealed intake store (server mode). Copy it
    (:meth:`harness.server_store.Stores.copy`); never write into it."""
    from harness.server_store import server_template

    return server_template(tmp_path_factory, INTAKE_TEMPLATE, _build_intake_store)


def intake_report_store(store, routes, *, error_line):
    """The product's default report store (``ApiReportStore``, ``work.beads.route: api``) over
    ``store``'s (a :class:`harness.server_store.ServerStore`) own ``bd serve``, started on the
    store's first API call. ``routes`` (``bd``'s named routes for the store, in its own-store
    environment) carry what the service cannot (create, state dimensions, gates); ``error_line``
    renders a failed ``bd`` result (the routes package's own ``err_line``)."""
    from beadhive.adapters.intake import ApiReportStore
    from beadhive.intake_beads import SessionReportApi
    from beadhive.testing.intake import SCOPE

    return ApiReportStore(
        routes,
        SCOPE,
        api=lambda: SessionReportApi(store.serve().session),
        error_line=error_line,
    )


def shared_bd_hive(tmp_path_factory):
    """This worker's scratch real-``bd`` conformance store and its ``bd serve``, built on first
    use.

    The caller's session fixture closes it at session end (``BdHive.close`` is idempotent, so
    every consuming module's fixture may); :mod:`harness.worker_exit` closes it when the worker
    exits without reaching that teardown (a ``SIGTERM``, a crashed session)."""
    from harness import worker_exit
    from harness.bd_serve import ApiBdHive
    from harness.shared_build import once_per_worker

    def build():
        hive = ApiBdHive(tmp_path_factory.mktemp("bdhive"))
        # Stopped at worker exit too, not only by a fixture's teardown: a worker the watchdog
        # SIGTERMs, or one that exits past a failed session, never leaks its servers (bh-k02fo2).
        worker_exit.at_exit(hive.close, key=BD_HIVE)
        return hive

    return once_per_worker(BD_HIVE, build)
