"""The read-only pair report for the bar of trust ADR Amendment PE.5 (bh-5la01g), on a planted
store."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

from beadhive.modules.work.application.trust_policy import expected_checks

ROOT = Path(__file__).parents[1]
pytestmark = pytest.mark.reads_repo(paths=["scripts/github_pair_report.py"])

_SPEC = importlib.util.spec_from_file_location(
    "github_pair_report", ROOT / "scripts" / "github_pair_report.py"
)
pair_report = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pair_report)

_CMD = "a" * 16
_START = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)


def _at(hours: int) -> dt.datetime:
    return _START + dt.timedelta(hours=hours)


def _tree(number: int) -> str:
    return f"{number:040x}"


def _write(path: Path, body: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body))


class Store:
    """A planted ``validation`` directory, and the local runs beside it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs: list[dict] = []

    def github(
        self,
        number: int,
        *,
        key: str = "stateful",
        hours: int = 0,
        red: bool = False,
        failed: str | None = None,
        boundary: str = "finish",
    ) -> None:
        """One trust report as the seam writes it for a shadow-era run at ``finish``."""
        url = f"https://github.invalid/runs/{number}"
        refused = {"accept-at", "dispatch-shape", *({"green"} if red else set())}
        refused |= {failed} if failed else set()
        checks = [
            {
                "name": name,
                "ok": name not in refused,
                "detail": "gh-actions with dispatch main-with-input is advisory at finish"
                if name == "dispatch-shape"
                else "",
            }
            for name in expected_checks(boundary)
        ]
        _write(
            self.root / "trust-reports" / _tree(number) / _CMD / f"gh-{number}.json",
            {
                "kind": "trust-report",
                "tree": _tree(number),
                "cmd_hash": _CMD,
                "key": key,
                "entry": {"name": "gh-actions"},
                "checks": checks,
                "boundary": boundary,
                "mode": "accept",
                "recorded_at": _at(hours).isoformat(),
                "binding": {"run_url": url},
            },
        )
        if red:
            _write(
                self.root / "advisory" / _tree(number) / f"{key}.shard-1-of-1.json",
                {
                    "kind": "advisory",
                    "outcome": "fail",
                    "tree": _tree(number),
                    "key": key,
                    "backend_name": "gh-actions",
                    "run_url": url,
                },
            )

    def local(self, number: int, verdict: str = "green", *, hours: int = 0, **extra) -> None:
        self.runs.append(
            {
                "schema": 1,
                "run_id": f"run-{number}-{len(self.runs)}",
                "tree": _tree(number),
                "command_hash": _CMD,
                "lifecycle": "completed",
                "verdict": verdict,
                "exit_code": 0 if verdict == "green" else 1,
                "reason": "command_exit",
                "phase": "merge",
                "finished_at": _at(hours).isoformat(),
                **extra,
            }
        )

    def both(self, number: int, **kw) -> None:
        self.github(number, **kw)
        self.local(number, hours=kw.get("hours", 0))

    def read(self) -> dict:
        return pair_report.read_pairs(self.root, self.runs)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "validation")


def _statuses(found: dict) -> dict[str, str]:
    return {p["tree"]: p["status"] for p in found["pairs"]}


def test_a_github_green_and_a_local_red_is_listed_with_both_runs_and_restarts_the_count(store):
    for number in range(1, 4):
        store.both(number, hours=number)
    store.github(9, hours=10)
    store.local(9, "red", hours=11)
    store.local(9, "green", hours=12)  # a retry that passed hides nothing
    landings = [_at(hours) for hours in (2, 5, 13, 14)]

    found = store.read()
    text = pair_report.render(found, landings)

    assert _statuses(found)[_tree(9)] == "contradicted"
    assert "GitHub: https://github.invalid/runs/9" in text
    assert "local:  run-9-3 (merge, 2026-12-01T11:00:00+00:00)" in text
    assert "Landings on main since the last such pair: 2\n" in text
    assert "4. NOT MET  no GitHub-green, local-red pair: 2 of 30 landings" in text


def test_shadow_carried_unrun_and_infrastructure_results_are_no_pairs(store):
    store.both(1)
    store.github(2, failed="fence")  # unverified: no result
    store.local(2)
    store.github(3)  # no local run, e.g. a carried verdict
    store.github(4)
    store.local(4, "red", reason="interrupted")
    store.github(5)
    store.local(5, provenance={"kind": "legacy_import"})
    store.github(6, red=True)
    store.local(6)
    _write(
        store.root / "attested" / _tree(7) / _CMD / "gh-7.json",
        {"kind": "attested", "key": "stateful", "tree": _tree(7)},
    )
    store.local(7)  # accepted and also run locally: counted apart, never as a pair

    found = store.read()

    assert _statuses(found) == {_tree(1): "agree", _tree(6): "github_stricter"}
    assert found["left_out"] == {
        "unverified": 1,
        "no local run": 3,
        "accepted, with a local run": 1,
        "unreadable files": 0,
    }


def test_a_bar_not_met_names_each_item_that_fails(store):
    store.both(1)

    text = pair_report.render(store.read(), [_at(1)])

    assert "3. NOT MET  pairs per key: stateful 1/100, root-composition 0/100, rust 0/100" in text
    assert "4. NOT MET  no GitHub-green, local-red pair: 1 of 30 landings" in text
    for number in (1, 2, 5):
        assert f"  {number}. UNKNOWN " in text
    assert text.endswith("May finish accept GitHub results? No: not met 3, 4; unknown 1, 2, 5.")


def test_what_the_store_cannot_show_is_never_reported_as_met(store):
    for number, key in enumerate(pair_report.KEYS * pair_report.PAIRS_NEEDED, start=1):
        store.both(number, key=key)
    landings = [_at(hours) for hours in range(1, 31)]

    clean = pair_report.render(store.read(), landings)
    store.github(9000)
    store.local(9000, "red")
    once_red = pair_report.render(store.read(), landings)

    assert "3. MET      pairs per key: enough" in clean
    assert "4. MET      no GitHub-green, local-red pair: 30 landings" in clean
    assert clean.endswith("Not shown; unknown 1, 2, 5.")
    assert "4. UNKNOWN  no GitHub-green, local-red pair: the store cannot show" in once_red


def test_the_script_reads_a_hives_store_and_the_merges_on_its_main(tmp_path: Path):
    hive = tmp_path / "hive"
    hive.mkdir()

    def git(*args: str, hours: int = 0) -> None:
        env = {**os.environ, "GIT_COMMITTER_DATE": _at(hours).isoformat()}
        subprocess.run(["git", "-C", str(hive), *args], check=True, capture_output=True, env=env)

    git("init", "-qb", "main")
    git("config", "user.email", "dummy@example.invalid")
    git("config", "user.name", "dummy")
    git("commit", "-qm", "chore: one", "--allow-empty")
    git("switch", "-qc", "bead")
    git("commit", "-qm", "feat: two", "--allow-empty")
    git("switch", "-q", "main")
    git("merge", "-q", "--no-ff", "bead", "-m", "chore(merge): bead", hours=5)
    planted = Store(hive / ".git" / "bh" / "validation")
    planted.both(1, hours=1)
    (run,) = planted.runs
    run.update(started_at=run["finished_at"])
    _write(planted.root / "runs" / run["run_id"] / "manifest.json", run)

    text = pair_report.report(hive)

    assert "stateful               1      1" in text
    assert "Landings on main since the first pair: 1\n" in text
