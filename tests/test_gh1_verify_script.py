"""`scripts/gh1_verify.py` (bh-dc5ova): the GH1 runbook's offline verification command.

Only refusal and usage paths run here: a real signed bundle needs a real run (GH1 itself). Every
pin is a planted dummy.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from beadhive import config

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.reads_repo(paths=["scripts/gh1_verify.py"])
TREE = "a" * 40
IDENTITY = (
    "https://github.com/example/example/.github/workflows/validate-dispatch.yml@refs/heads/main"
)


@pytest.fixture
def script():
    spec = importlib.util.spec_from_file_location("gh1_verify", ROOT / "scripts" / "gh1_verify.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _args(tmp_path: Path, **over) -> list[str]:
    (tmp_path / "att.json").write_text("{}")
    (tmp_path / "bundle.jsonl").write_text("{}")
    base = {
        "--entry": "gh-actions",
        "--attestation": str(tmp_path / "att.json"),
        "--bundle": str(tmp_path / "bundle.jsonl"),
        "--tree": TREE,
        "--key": "docs",
        "--cmd-hash": "0123456789abcdef",
        "--repo": str(tmp_path),
        **over,
    }
    return [part for pair in base.items() for part in pair]


def _config(monkeypatch, tmp_path, **pins):
    work = {
        "validation_trust": {"gh-actions": {"type": "gh-actions", "mode": "shadow", "pins": pins}}
    }
    monkeypatch.setattr(config, "load", lambda: {"work": work})
    monkeypatch.setattr(config, "home", lambda: tmp_path / "home")


def test_no_trust_entry_is_a_usage_error_not_a_verdict(script, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "load", lambda: {"work": {}})
    assert script.main(_args(tmp_path)) == 2
    assert "no work.validation_trust.gh-actions" in capsys.readouterr().err


def test_incomplete_pins_are_refused_never_verified(script, monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, identity=IDENTITY)
    assert script.main(_args(tmp_path)) == 1
    assert "refused: pins-incomplete" in capsys.readouterr().out


def test_a_missing_trusted_root_names_where_to_install_it(script, monkeypatch, tmp_path, capsys):
    _config(
        monkeypatch,
        tmp_path,
        identity=IDENTITY,
        source_ref="refs/heads/main",
        repository_id=1,
        trusted_root_sha256="b" * 64,
    )
    assert script.main(_args(tmp_path)) == 2
    assert "validation/trusted-roots/" + "b" * 64 + ".jsonl" in capsys.readouterr().err


def test_an_unreadable_attestation_is_a_usage_error(script, monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path, identity=IDENTITY)
    args = _args(tmp_path, **{"--attestation": str(tmp_path / "missing.json")})
    assert script.main(args) == 2
    assert "cannot run" in capsys.readouterr().err
