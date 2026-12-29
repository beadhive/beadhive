"""``bh config get`` and ``bh hive status`` answer the same on their own tree as on the full one
(bh-jll5jw): output, errors and exit code, each in its own process, on planted hosts of each kind.

Nothing real is reached: the SQL and api routes get a store faked below the config load, and the
damaged host a config file that does not parse.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from tests.test_cli_fastpath_bd import _OUTAGE_PRELUDE, _process, _sql_host

pytestmark = pytest.mark.reads_repo(paths=["packages/*/src/**", "src/beadhive/**"])

_HIVE = "- {provider: github, org: acme, repo: tool, prefix: tl, kind: prototype}\n"
_FLEET = (
    "schema_version: 1\nproviders: [github]\n"
    "orgs:\n  acme: {code: ac, policy: personal}\n"
    f"managed_repos:\n  {_HIVE}"
)
_QUIET = "otel:\n  enabled: false\n"
#: A central-HQ host refuses a fleet that does not commit its HQ mode.
_CENTRAL_FLEET = _FLEET + "hq:\n  mode: dolt-server\n"

_API_PRELUDE = """
import os
from beadhive import config_store
from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot
class _Store:
    def load_snapshot(self):
        docs = (FleetConfigDocument("fleet.yaml", os.environ["PLANTED_FLEET"]),)
        now = 1_800_000_000.0
        return FleetConfigSnapshot("sql:fixture", "a" * 32, "gen", now, now + 300, docs)
config_store._sql_attachment = lambda api, host=None, **_: (_Store(), _Store().load_snapshot())
"""


def _home(tmp_path: Path, config: str) -> Path:
    home = tmp_path / "home" / ".beadhive"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(config)
    return home


def _no_hq(tmp_path: Path) -> tuple[dict, str]:
    _home(tmp_path, _FLEET + _QUIET)
    return {}, ""


def _local_hq(tmp_path: Path) -> tuple[dict, str]:
    home = _home(tmp_path, "{}\n")  # with an HQ checkout, fleet keys belong there
    (home / "hq").mkdir()
    (home / "hq" / "fleet.yaml").write_text(_FLEET + _QUIET)
    subprocess.run(["git", "init", "-q", str(home / "hq")], check=True)
    return {}, ""


def _sql(fail: str):
    def plant(tmp_path: Path) -> tuple[dict, str]:
        env = _sql_host(tmp_path, fail)
        return {**env, "ZLSNG_FLEET": _CENTRAL_FLEET}, _OUTAGE_PRELUDE

    return plant


def _api(tmp_path: Path) -> tuple[dict, str]:
    api = {"url": "https://hq.invalid", "floor_path": str(tmp_path / "floor.json")}
    _home(tmp_path, json.dumps({"otel": {"enabled": False}, "hq": {"route": "api", "api": api}}))
    return {"BH_HQ_AUTHORITY_MODE": "trusted", "PLANTED_FLEET": _CENTRAL_FLEET}, _API_PRELUDE


def _unparsable(tmp_path: Path) -> tuple[dict, str]:
    _home(tmp_path, "schema_version: [1\n")
    return {}, ""


def _refused(tmp_path: Path) -> tuple[dict, str]:
    _home(tmp_path, "schema_version: 1\nproviders: notalist\n" + _QUIET)
    return {}, ""


def _missing(tmp_path: Path) -> tuple[dict, str]:
    return {}, ""


HOSTS = {
    "no hq": _no_hq,
    "local hq": _local_hq,
    "sql route": _sql("none"),
    "sql route, hq down": _sql("all"),
    "api route": _api,
    "unparsable config": _unparsable,
    "refused config": _refused,
    "no config": _missing,
}

#: What a host where the config loads is asked; a host where it does not answers these two.
COMMANDS = [
    ["config", "get", "providers"],
    ["config", "get", "managed_repos", "--scope", "fleet"],
    ["config", "get", "no.such.key"],
    ["config", "get", "providers", "--scope", "nowhere"],
    ["config", "get", "providers", "--scope", "host", "--hive", "tl"],
    ["config", "get", "providers", "--hive", "tl"],
    ["config", "get", "providers", "--hive", "no-such-hive"],
    ["config", "get"],
    ["config", "get", "providers", "--bogus"],
    ["hive", "status"],
    ["hive", "status", "--json"],
    ["hive", "status", "--hive", "tl"],
    ["hive", "status", "--hive", "no-such-hive"],
    ["hive", "status", "--bogus"],
]
_BOTH = [["config", "get", "providers"], ["hive", "status", "--json"]]
_LOADS = ("no hq", "local hq", "sql route", "api route")
CASES = [(host, argv) for host in HOSTS for argv in (COMMANDS if host in _LOADS else _BOTH)]


def _answer(outcome: dict) -> tuple:
    stderr = outcome["stderr"]
    if str(outcome["code"]).startswith("uncaught:"):
        stderr = stderr.strip().splitlines()[-1]  # the frames above differ with the tree
    return outcome["code"], outcome["stdout"], stderr, outcome["bd"]


@pytest.mark.parametrize("host, argv", CASES, ids=[f"{h}: {' '.join(a)}" for h, a in CASES])
def test_the_leaf_tree_answers_as_the_full_tree_does(tmp_path, host, argv):
    answers = {}
    for tree, full in (("fast", False), ("full", True)):
        root = tmp_path / tree
        env, prelude = HOSTS[host](root)
        outcome = _process(argv, root, full=full, env=env, prelude=prelude)
        outcome["stdout"] = outcome["stdout"].replace(str(root), "<root>")
        outcome["stderr"] = outcome["stderr"].replace(str(root), "<root>")
        answers[tree] = _answer(outcome)

    assert answers["fast"] == answers["full"]
    if host in _LOADS and argv == _BOTH[0]:  # the planted host really loads
        code, stdout = answers["fast"][:2]
        assert (code, stdout.strip()) == (0, '["github"]'), answers["fast"][2]
