"""Loaded with ``-p`` into the child session of ``tests/test_integration_template_churn.py``.

It interleaves the collected items across modules, counts every fixture setup per registering
module, and writes the counts to ``--template-churn-report`` once the session has finished. The
report is written in one rename, so the parent reads all of it or finds none (bh-g5wlp1).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

_SETUPS: Counter[tuple[str, str]] = Counter()


def pytest_addoption(parser) -> None:
    parser.addoption("--template-churn-report", required=True)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items) -> None:
    """Round-robin the items across modules: the worst case LPT packing produces."""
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
def pytest_fixture_setup(fixturedef, request):
    module = fixturedef.baseid.split("::")[0]  # the module that registers the fixture
    _SETUPS[module, fixturedef.argname] += 1
    yield


def pytest_sessionfinish(session) -> None:
    report = Path(session.config.getoption("--template-churn-report"))
    partial = report.with_name(f"{report.name}.partial")
    partial.write_text(json.dumps([[*key, count] for key, count in _SETUPS.items()]))
    partial.replace(report)
