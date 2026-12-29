"""The read-only pair report for the bar of trust ADR Amendment PE.5 (bh-5la01g), on a planted
store."""

from __future__ import annotations

import datetime as dt
import importlib.util
import inspect
import json
import os
import subprocess
from pathlib import Path

import pytest

from beadhive.modules.work.application import trust_policy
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


def _landed(*hours: int, trees: range | None = None) -> list[tuple[dt.datetime, str]]:
    """Landings at ``hours``; each tree is its hour unless ``trees`` names them."""
    return [(_at(hour), _tree(n)) for hour, n in zip(hours, trees or hours, strict=True)]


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
        stem: str = "",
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
            self.root / "trust-reports" / _tree(number) / _CMD / f"gh-{number}{stem}.json",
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

    def accepted(self, number: int, *, key: str = "stateful", hours: int = 0) -> None:
        """One accepted result, as the seam writes it: no trust report beside it."""
        _write(
            self.root / "attested" / _tree(number) / _CMD / f"gh-{number}.json",
            {
                "kind": "attested",
                "key": key,
                "tree": _tree(number),
                "binding": {"run_url": f"https://github.invalid/runs/{number}"},
                "signature": {"signed_at": _at(hours).isoformat()},
            },
        )

    def read(self) -> dict:
        return pair_report.read_pairs(self.root, self.runs)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "validation")


def _statuses(found: dict) -> dict[str, str]:
    return {p["tree"]: p["status"] for p in found["pairs"]}


def test_a_github_green_and_a_local_red_is_listed_with_both_runs_and_restarts_the_count(store):
    for number in (2, 5, 13, 14):
        store.both(number, hours=number)
    store.github(9, hours=10)
    store.local(9, "red", hours=11, bead="bh-x", artifacts={"gate_log": "/logs/gate.log"})
    store.local(9, "green", hours=12)  # a retry that passed hides nothing
    landings = _landed(2, 5, 13, 14, 15)  # nothing compared the last

    found = store.read()
    text = pair_report.render(found, landings)

    assert _statuses(found)[_tree(9)] == "contradicted"
    assert "GitHub: https://github.invalid/runs/9" in text
    assert "local:  run-9-4 (merge, 2026-12-01T11:00:00+00:00)" in text
    assert "bead bh-x, exit 1, log /logs/gate.log" in text
    assert "Landings on main since the last such pair: 2 compared, 3 landed\n" in text
    assert "4. NOT MET  no GitHub-green, local-red pair: 2 of 30 compared landings" in text
    assert "this host's store only" in text


def test_shadow_carried_unrun_and_infrastructure_results_are_no_pairs(store):
    store.both(1)
    store.github(2, failed="fence")  # unverified: no result
    store.local(2)
    store.github(3)  # no local run, e.g. a carried verdict
    store.local(3, phase="full-gate-key")  # written for a key the full run did not run
    store.github(4)
    store.local(4, "red", reason="interrupted")
    store.github(5)
    store.local(5, provenance={"kind": "legacy_import"})
    store.github(6, red=True)
    store.local(6)
    store.accepted(7)
    _write(store.root / "attested" / _tree(7) / _CMD / "gh-7.attestation.json", {})
    store.local(7)  # accepted and also run locally: counted apart, never as a pair

    found = store.read()

    assert _statuses(found) == {_tree(1): "agree", _tree(6): "github_stricter"}
    assert found["left_out"] == {
        "unverified": 1,
        "no local run": 3,
        "accepted, with a local run": 1,
    }
    assert found["unreadable"] == 0 and found["contradicted"] == []


def test_a_bar_not_met_names_each_item_that_fails(store):
    store.both(1)

    text = pair_report.render(store.read(), _landed(1, trees=range(1, 2)))

    assert "3. NOT MET  pairs per key: stateful 1/100, root-composition 0/100, rust 0/100" in text
    assert "4. NOT MET  no GitHub-green, local-red pair: 1 of 30 compared landings" in text
    for number in (1, 2, 5):
        assert f"  {number}. UNKNOWN " in text
    assert text.endswith("May finish accept GitHub results? No: not met 3, 4; unknown 1, 2, 5.")


def _thirty_clean(store: Store) -> list[tuple[dt.datetime, str]]:
    """A store that meets items 3 and 4: every key has its pairs, 30 landings are compared."""
    for number, key in enumerate(pair_report.KEYS * pair_report.PAIRS_NEEDED, start=1):
        store.both(number, key=key)
    return _landed(*range(1, 31))


_MET = "4. MET      no GitHub-green, local-red pair: 30 compared landings"


def test_what_the_store_cannot_show_is_never_reported_as_met(store):
    landings = _thirty_clean(store)

    clean = pair_report.render(store.read(), landings)
    store.github(9000)
    store.local(9000, "red")
    once_red = pair_report.render(store.read(), landings)

    assert "3. MET      pairs per key: enough" in clean
    assert _MET in clean
    assert clean.endswith("Not shown; unknown 1, 2, 5.")
    assert "4. UNKNOWN  no GitHub-green, local-red pair: the store cannot show" in once_red


def test_an_accepted_result_with_a_local_red_restarts_the_count(store):
    landings = _thirty_clean(store)
    store.accepted(9000, hours=40)
    store.local(9000, "red", hours=40)

    found = store.read()
    text = pair_report.render(found, landings)

    assert "tree 000000000000 (accepted result, not in the totals)" in text
    assert "GitHub: https://github.invalid/runs/9000" in text
    assert "4. NOT MET  no GitHub-green, local-red pair: 0 of 30" in text
    assert _tree(9000) not in _statuses(found)


def test_a_later_unverified_report_hides_no_verified_green(store):
    landings = _thirty_clean(store)
    store.github(9000, hours=40)
    store.github(9000, hours=41, failed="fence", stem="-again")
    store.local(9000, "red", hours=42)

    found = store.read()

    assert _statuses(found)[_tree(9000)] == "contradicted"
    assert _MET not in pair_report.render(found, landings)


@pytest.mark.parametrize("where", ["trust-reports", "attested", "runs"])
def test_unreadable_evidence_leaves_item_4_unknown(store, where):
    landings = _thirty_clean(store)
    name = "run-x/manifest.json" if where == "runs" else f"{_tree(9000)}/{_CMD}/gh-9000.json"
    (store.root / where / name).parent.mkdir(parents=True)
    (store.root / where / name).write_text('{"kind": "trunc')
    _runs, unreadable = pair_report.read_runs(store.root)

    text = pair_report.render(pair_report.read_pairs(store.root, store.runs, unreadable), landings)

    assert "Unreadable evidence: 1" in text
    assert "4. UNKNOWN  no GitHub-green, local-red pair: some evidence cannot be read" in text


def test_a_red_of_unknown_time_and_uncompared_landings_prove_nothing(store):
    landings = _thirty_clean(store)

    uncompared = pair_report.render(store.read(), _landed(*range(1, 31), trees=range(500, 530)))
    store.github(9000)
    store.local(9000, "red", finished_at=None)
    timeless = pair_report.render(store.read(), landings)

    assert "0 compared, 30 landed" in uncompared and _MET not in uncompared
    assert "4. UNKNOWN " in timeless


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
    (when, tree) = pair_report.landings_on_main(hive)[0]
    assert when == _at(5) and len(tree) == 40
    planted = Store(hive / ".git" / "bh" / "validation")
    planted.both(1, hours=1)
    (run,) = planted.runs
    run.update(started_at=run["finished_at"])
    _write(planted.root / "runs" / run["run_id"] / "manifest.json", run)

    text = pair_report.report(hive)

    assert "stateful               1      1" in text
    assert "Landings on main in all: 0 compared, 1 landed\n" in text


def test_the_finish_wording_the_script_opens_is_the_seams_own():
    """A reworded refusal would leave every ``finish`` result unverified, and so uncompared."""
    assert "is advisory at {boundary}" in inspect.getsource(trust_policy)


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists any folder")
def test_a_folder_that_cannot_be_listed_is_unreadable_evidence(store):
    store.both(1)
    closed = store.root / "trust-reports" / _tree(2)
    closed.mkdir()
    closed.chmod(0)
    try:
        assert store.read()["unreadable"] == 1
    finally:
        closed.chmod(0o700)
