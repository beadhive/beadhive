"""Guard: the integration lane's expensive templates are not rebuilt when modules interleave.

LPT packing runs tests from different modules interleaved on every xdist worker, and pytest tears
a module-scoped fixture down each time a worker moves to another module, so a module-scoped
template was built again on every return (spike bh-dbq2fi, E6). This plans a real collection of
the consuming modules, interleaved one test per module at a time, and COUNTS how often each
template fixture is set up per module: at most once (bh-tx6h9q). Nothing is built:
``--setup-plan`` runs no fixture and no test. The plan runs in a fresh interpreter (bh-g5wlp1).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration  # its subject is the integration lane's fixtures

ROOT = Path(__file__).resolve().parents[1]

#: The template fixture each consuming module uses, by module file.
TEMPLATES = {
    "tests/test_intake_bead_store_int.py": "template",
    "tests/test_intake_dimension_reset_int.py": "template",
    "tests/test_intake_hold_int.py": "template",
    "tests/test_intake_investigate_int.py": "template",
    "tests/test_intake_link_int.py": "template",
    "tests/test_intake_milestones_int.py": "template",
    "tests/test_runtime_conformance.py": "bd_hive",
    "tests/test_seat_manager_conformance.py": "bd_hive",
    "tests/test_hq_authority_backend.py": "_prepared_hqs",
    "tests/test_hq_authority_trusted_publish.py": "_prepared_hqs",
    "tests/test_hq_authority_trusted.py": "_prepared_hqs",
    "tests/test_hq_authority_fleet_mode.py": "_prepared_hqs",
    "tests/test_hq_admission.py": "_prepared_hqs",
    "tests/test_hq_authority_ceiling.py": "_prepared_hqs",
    "tests/test_hq_authority_no_expiry.py": "_prepared_hqs",
    "tests/test_hq_authority_modes_acceptance_int.py": "_prepared_hqs",
    "tests/test_hq_seed_roundtrip_int.py": "_prepared_hqs",
    "tests/test_integration_templates_int.py": "bd_hive",
}


def _plan_setups(tmp_path: Path) -> dict[tuple[str, str], int]:
    """Setup counts of the watched fixtures from a ``--setup-plan`` of their modules, in a fresh
    interpreter. An in-process run (``pytester.inline_run``) restores ``sys.modules`` but not the
    submodule attributes it sets on packages that stay loaded, so later tests got stale
    ``beadhive`` modules (bh-g5wlp1). A failed child or a missing report fails the test."""
    report = tmp_path / "setups.json"
    env = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "--setup-plan", "-q", "-n0", "-p", "no:cacheprovider"]
        + ["-p", "tests.harness.template_churn_plugin", f"--template-churn-report={report}"]
        + list(TEMPLATES),
        cwd=ROOT,
        env={**env, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert report.is_file(), f"the child wrote no report:\n{run.stdout}{run.stderr}"
    return {
        (module, fixture): count
        for module, fixture, count in json.loads(report.read_text())
        if TEMPLATES.get(module) == fixture
    }


def test_no_template_fixture_is_set_up_twice_in_one_module_under_interleaving(
    tmp_path: Path,
) -> None:
    setups = _plan_setups(tmp_path)
    modules = {module for module, _ in setups}
    assert modules == set(TEMPLATES), "a consuming module no longer uses its template"
    churned = {key: count for key, count in setups.items() if count > 1}
    assert churned == {}, f"template fixtures set up more than once per module: {churned}"


# Loaded with ``-p`` into the child session of the test below, around the test above. One consuming
# module is enough there: the subject is this process's module state, not the counts.
_STATE_PROBE = """
import importlib
import sys

import pytest

_ONE_MODULE = "tests/test_hq_authority_backend.py"


def _beadhive_state():
    return {
        (name, attr): id(value)
        for name, module in list(sys.modules.items())
        if name.split(".")[0].startswith("beadhive")
        for attr, value in list(vars(module).items())
    }


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    assert "beadhive.writer_adopt" not in sys.modules, "the not-loaded case needs it unloaded"
    item.module.TEMPLATES = {_ONE_MODULE: item.module.TEMPLATES[_ONE_MODULE]}
    before = _beadhive_state()
    result = yield
    after = _beadhive_state()
    keys = before.keys() | after.keys()
    changed = sorted(key for key in keys if before.get(key) != after.get(key))
    assert not changed, f"the nested run changed beadhive module state: {changed[:20]}"
    from beadhive import writer_adopt  # takes a stale attribute of the package if one is left
    storage = importlib.import_module("beadhive_hq_storage")
    assert writer_adopt.Applied is storage.Applied, "a later import got a stale module"
    return result
"""


def test_the_nested_run_leaves_no_beadhive_module_state_behind(tmp_path: Path) -> None:
    """Its own interpreter, with an empty ``BH_HOME``: then session start loads no HQ modules, so
    what the nested run would leave behind does not depend on this host's config cache."""
    (tmp_path / "state_probe.py").write_text(_STATE_PROBE)
    node = (
        "tests/test_integration_template_churn.py"
        f"::{test_no_template_fixture_is_set_up_twice_in_one_module_under_interleaving.__name__}"
    )
    path = os.pathsep.join(filter(None, [str(tmp_path), os.environ.get("PYTHONPATH")]))
    env = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-n0", "-q", "-p", "no:cacheprovider"]
        + ["-p", "state_probe", node],
        cwd=ROOT,
        env={**env, "PYTHONPATH": path, "BH_HOME": str(tmp_path / "bh-home")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed" in run.stdout, run.stdout + run.stderr
