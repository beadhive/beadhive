"""``beadhive_bd_cli`` imports each name when first asked for it (bh-lx768n): the gate and read
routes must not bring in ``beadhive_core`` and the generated ``bd serve`` models."""

from __future__ import annotations

import subprocess
import sys

import pytest

import beadhive_bd_cli

pytestmark = pytest.mark.reads_repo(paths=["packages/*/src/**"])

_LOADED = """
import sys
{statement}
print(sorted(m for m in ("beadhive_core", "bd_api_v0_client") if m in sys.modules))
"""


@pytest.mark.parametrize(
    "statement, loaded",
    [
        ("import beadhive_bd_cli", "[]"),
        ("from beadhive_bd_cli.gates import query_args", "[]"),
        ("from beadhive_bd_cli import BdTransport, coordination, names_bead, reads", "[]"),
        ("from beadhive_bd_cli import CliRoutes", "[]"),
        ("from beadhive_bd_cli import CliIssues", "['bd_api_v0_client', 'beadhive_core']"),
    ],
)
def test_an_import_loads_the_generated_models_only_where_needed(statement, loaded):
    done = subprocess.run(
        [sys.executable, "-c", _LOADED.format(statement=statement)],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )

    assert done.stdout.strip() == loaded


def test_every_public_name_resolves():
    missing = [name for name in beadhive_bd_cli.__all__ if not hasattr(beadhive_bd_cli, name)]

    assert missing == []
    assert not hasattr(beadhive_bd_cli, "NoSuchName")
