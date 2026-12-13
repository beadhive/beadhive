"""scripts/native-fallback-share.py: the invocation-share report (bh-fveysw).

Driven in-process on planted logs and a planted repo root under ``tmp_path``; nothing reads the
real ``~/.beadhive`` or this checkout. The line format is the one
``crates/beadhive/src/native/counter.rs`` writes (its own tests pin the writer side).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(paths=["scripts/native-fallback-share.py"])

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "native-fallback-share.py"
_spec = importlib.util.spec_from_file_location("native_fallback_share", SCRIPT)
assert _spec is not None and _spec.loader is not None
share = importlib.util.module_from_spec(_spec)
sys.modules["native_fallback_share"] = share
_spec.loader.exec_module(share)


def _line(kind: str, op: str, reason: str = "-") -> str:
    return f"1\t1700000000\t{kind}\t{op}\t{reason}"


def _plant_log(home: Path, lines: list[str], rotated: list[str] | None = None) -> None:
    log = home / "native" / "invocations.log"
    log.parent.mkdir(parents=True)
    log.write_text("".join(f"{x}\n" for x in lines))
    if rotated is not None:
        log.with_name("invocations.log.1").write_text("".join(f"{x}\n" for x in rotated))


def _plant_root(root: Path, owned: list[str], total: int) -> None:
    (root / "docs/schemas/wire/v9.9.9").mkdir(parents=True)
    (root / "docs/schemas/wire/index.json").write_text(json.dumps({"latest": "9.9.9"}))
    ops = [{"name": f"op.{i}"} for i in range(total)]
    (root / "docs/schemas/wire/v9.9.9/operation-catalog-v1.json").write_text(
        json.dumps({"operations": ops})
    )
    (root / "tests/oracle").mkdir(parents=True)
    (root / "tests/oracle/native-owned.json").write_text(json.dumps({"native": owned}))


def test_prints_per_operation_counts_and_both_shares(tmp_path, capsys):
    _plant_log(
        tmp_path / "home",
        [
            _line("native", "config.get"),
            _line("native", "config.get"),
            _line("delegated", "config.get", "a_key_that_is_not_set"),
            _line("delegated", "work.claim", "not_native-owned"),
            _line("native", "--version"),
        ],
        rotated=[_line("delegated", "unrecognised", "not_a_command_of_the_tree")],
    )
    _plant_root(tmp_path / "repo", ["config.get", "work.list"], 10)
    code = share.main(["--home", str(tmp_path / "home"), "--root", str(tmp_path / "repo")])
    out = capsys.readouterr().out
    assert code == 0
    assert "config.get" in out and "work.claim" in out and "unrecognised" in out
    row = next(x for x in out.splitlines() if x.startswith("config.get"))
    assert row.split()[1:3] == ["2", "1"]
    assert "invocation fallback share: 50.0% (3 of 6 invocations delegated, " in out
    assert "static fallback share:     80.0% (8 of 10 operations not native-owned)" in out
    # Catalog operations only: config.get 2/1, work.claim 0/1 -> 2 of 4 (the buckets drop out).
    assert "catalog-operation share:   50.0% (2 of 4 catalog-operation invocations" in out
    assert "span: 2023-11-14T22:13:20Z .. 2023-11-14T22:13:20Z" in out
    assert "scope: counts only the `bh` entry through the Rust shim" in out
    assert "other 4 entry names" in out


def test_the_span_and_catalog_only_share_in_json(tmp_path, capsys):
    _plant_log(
        tmp_path / "h",
        [
            "1\t200\tnative\t--version\t-",
            "1\t100\tdelegated\tunrecognised\tx",
            "1\t300\tdelegated\twork.claim\tx",
        ],
    )
    assert share.main(["--home", str(tmp_path / "h"), "--root", str(tmp_path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["first_at"], data["last_at"]) == (100, 300)
    assert data["invocation_fallback_share"] == pytest.approx(2 / 3)
    assert (data["catalog_invocations"], data["catalog_fallback_share"]) == (1, 1.0)


def test_no_catalog_operation_gives_no_catalog_share(tmp_path, capsys):
    _plant_log(tmp_path / "h", [_line("native", "--version")])
    assert share.main(["--home", str(tmp_path / "h"), "--root", str(tmp_path)]) == 0
    assert "catalog-operation share:   n/a" in capsys.readouterr().out


def test_json_form_carries_the_same_numbers(tmp_path, capsys):
    _plant_log(tmp_path / "h", [_line("native", "a.b"), _line("delegated", "a.b", "x")])
    assert (
        share.main(
            ["--log", str(tmp_path / "h/native/invocations.log"), "--root", str(tmp_path), "--json"]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data["invocations"] == 2 and data["invocation_fallback_share"] == 0.5
    assert data["operations"]["a.b"] == {"native": 1, "delegated": 1, "fallback_share": 0.5}
    assert data["static_fallback_share"] is None  # no repo inputs under that root


def test_malformed_lines_are_skipped_and_counted(tmp_path, capsys):
    _plant_log(
        tmp_path / "h", ["junk", "2\t1\tnative\tx\t-", _line("native", "x"), "1\t1\tmaybe\tx\t-"]
    )
    assert share.main(["--home", str(tmp_path / "h"), "--root", str(tmp_path)]) == 0
    assert "skipped 3 malformed line(s)" in capsys.readouterr().out


def test_a_missing_or_empty_log_fails_rather_than_reading_zero(tmp_path, capsys):
    assert share.main(["--home", str(tmp_path / "none")]) == 1
    assert "no counter log" in capsys.readouterr().err
    _plant_log(tmp_path / "h", ["junk"])
    assert share.main(["--home", str(tmp_path / "h")]) == 1
    assert "no valid invocation line" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("env", "want"),
    [
        ({"BH_HOME": "/a", "WS_HOME": "/b"}, Path("/a")),
        ({"BH_HOME": "", "WS_HOME": "/b"}, Path("/b")),
    ],
)
def test_home_resolves_as_the_shim_does(env, want):
    assert share.bh_home(env) == want
