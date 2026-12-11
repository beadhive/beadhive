"""AGF harness: supervised + agent-local modalities × work-graph shapes, on real bd.

Validation = the integration branch's git history (authors, verified signatures, branch
names, merge structure). Every case's hive is server mode (bh-9u3pu8): a copy of one sealed
template with its own server and its own ``bd serve``, so the work verbs' bead CRUD takes the
Beads API route (``work.beads.route: api``). One deliberate case,
:func:`test_modality_shape_on_the_cli_route` (:data:`CLI_ROUTE_CASE`), drives the same flow on the
CLI route (``work.beads.route: cli``, no ``bd serve``), so the work verbs' ``bd`` route keeps a
real-``bd`` end-to-end run.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from harness import graph
from harness.beads import skip_if_no_bd
from harness.hive import make_hive, server_beads_template, template_digest
from harness.modalities import AgentLocalModality, SupervisedModality, run_flow
from harness.render import Timeline, diff_report
from harness.server_store import Stores, stores

pytestmark = [pytest.mark.integration, skip_if_no_bd]

MODALITIES = {"supervised": SupervisedModality, "agent-local": AgentLocalModality}
SHAPES = {
    "diamond": graph.diamond,
}


@pytest.fixture(scope="session")
def agf_beads_template(tmp_path_factory):
    """One read-only-by-contract sealed server-mode seed for the run; every case receives a
    deep, independently mutable copy."""
    with _profile_stage("_shared", "hive_template_setup"):
        template = server_beads_template(tmp_path_factory, batch_writes=True)
    before = template_digest(template)
    yield template
    assert template_digest(template) == before, "an AGF case mutated the shared bd template"


@pytest.fixture
def hive_stores(tmp_path) -> Iterator[Stores]:
    """The case's server-mode hive store, its service and server stopped by pid at teardown."""
    with stores(tmp_path) as held:
        yield held


def _command_name(args) -> str:
    """Stable, low-cardinality command name for the opt-in AGF benchmark profile."""
    argv = args.split() if isinstance(args, str) else [str(arg) for arg in (args or [])]
    if not argv:
        return "unknown"
    tool = Path(argv[0]).name
    options_with_values = {"-C", "-c", "--actor", "--config-env", "--git-dir", "--work-tree"}
    operation = ""
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg in options_with_values:
            index += 2
        elif arg.startswith("-"):
            index += 1
        else:
            operation = arg
            break
    return " ".join(part for part in (tool, operation) if part)


@contextlib.contextmanager
def _profile_stage(label: str, stage: str):
    """Append one stage sample when ``AGF_PROFILE`` names an NDJSON output file.

    Patching ``subprocess.Popen`` at this outer seam counts every direct command made by the
    harness and product during the stage. The profile is opt-in, process-local, and each stage
    writes one append-only line, so focused xdist runs remain independently attributable.
    """
    output = os.environ.get("AGF_PROFILE")
    if not output:
        yield
        return

    original = subprocess.Popen
    commands: Counter[str] = Counter()

    def counted_popen(*popenargs, **kwargs):
        args = kwargs.get("args", popenargs[0] if popenargs else [])
        commands[_command_name(args)] += 1
        return original(*popenargs, **kwargs)

    started = time.monotonic()
    subprocess.Popen = counted_popen
    try:
        yield
    finally:
        subprocess.Popen = original
        sample = {
            "label": label,
            "stage": stage,
            "seconds": round(time.monotonic() - started, 6),
            "command_count": sum(commands.values()),
            "commands": dict(sorted(commands.items())),
        }
        with Path(output).open("a") as stream:
            stream.write(json.dumps(sample, sort_keys=True) + "\n")


#: The matrix case that also runs on the CLI route (bh-9u3pu8): the agent seat's modality on a
#: dependency diamond, so assign/claim/submit/merge each see blocked and ready work through ``bd``.
CLI_ROUTE_CASE = ("agent-local", "diamond")


def test_cli_route_case_names_an_existing_modality_and_shape():
    modality, shape = CLI_ROUTE_CASE
    assert modality in MODALITIES
    assert shape in SHAPES


@pytest.mark.parametrize("shape_name", list(SHAPES))
@pytest.mark.parametrize("mod_name", list(MODALITIES))
def test_modality_shape(world, agf_beads_template, hive_stores, mod_name, shape_name):
    _run_case(world, agf_beads_template, hive_stores, mod_name, shape_name)


def test_modality_shape_on_the_cli_route(world, agf_beads_template, hive_stores):
    _run_case(world, agf_beads_template, hive_stores, *CLI_ROUTE_CASE, route="cli")


def _run_case(world, template, held: Stores, mod_name, shape_name, *, route: str = "") -> None:
    modality = MODALITIES[mod_name](world)
    label = f"{mod_name}/{shape_name}" + (f"/{route}" if route else "")
    work = modality.work_block()
    if route:
        work = {**work, "beads": {"route": route}}
    with _profile_stage(label, "hive_creation"):
        hive = make_hive(
            world,
            work=work,
            batch_bd_writes=True,
            beads_template=template,
            stores=held,
        )
    with _profile_stage(label, "graph_construction"):
        ids = SHAPES[shape_name](hive)
    with _profile_stage(label, "workflow"):
        order = run_flow(hive, ids, modality, label=label)
    assert set(order) == set(ids)  # everything landed, no deadlock

    # The integration history (authors, signatures, branch names, --no-ff merge structure)
    # must match the fixture's expectation. AGF_RENDER=all|diff renders it; see `just`.
    with _profile_stage(label, "timeline_rendering"):
        expected = Timeline.from_expected(label, world, modality, order)
        actual = Timeline.from_actual(label, hive)
        assert diff_report(expected, actual), "history diverged — run `just render-int diff` to see"
