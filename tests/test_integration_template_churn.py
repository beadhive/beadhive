"""Guard: the integration lane's expensive templates are not rebuilt when modules interleave.

LPT packing runs tests from different modules interleaved on every xdist worker, and pytest tears
a module-scoped fixture down each time a worker moves to another module, so a module-scoped
template was built again on every return (spike bh-dbq2fi, E6). This plans a real collection of
the consuming modules, interleaved one test per module at a time, and COUNTS how often each
template fixture is set up per module: at most once (bh-tx6h9q). Nothing is built:
``--setup-plan`` runs no fixture and no test.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]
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


class _InterleaveAndCount:
    """Round-robin the collected items across modules (the worst case LPT packing produces) and
    count each watched fixture's setups per module file."""

    def __init__(self) -> None:
        self.setups: Counter[tuple[str, str]] = Counter()
        self.modules: set[str] = set()

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items) -> None:
        queues: dict[str, list] = {}
        for item in items:
            queues.setdefault(item.nodeid.split("::")[0], []).append(item)
        interleaved = []
        while any(queues.values()):
            for queue in queues.values():
                if queue:
                    interleaved.append(queue.pop(0))
        items[:] = interleaved

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        module = fixturedef.baseid.split("::")[0]  # the module that registers the fixture
        if TEMPLATES.get(module) == fixturedef.argname:
            self.modules.add(module)
            self.setups[module, fixturedef.argname] += 1
        yield


def test_no_template_fixture_is_set_up_twice_in_one_module_under_interleaving(
    pytester, monkeypatch
) -> None:
    monkeypatch.chdir(ROOT)
    plan = _InterleaveAndCount()
    run = pytester.inline_run(
        "--setup-plan", "-q", "-p", "no:cacheprovider", *TEMPLATES, plugins=[plan]
    )
    assert run.ret == 0, run.ret
    assert plan.modules == set(TEMPLATES), "a consuming module no longer uses its template"
    churned = {key: count for key, count in plan.setups.items() if count > 1}
    assert churned == {}, f"template fixtures set up more than once per module: {churned}"
