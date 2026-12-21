"""Golden receipts for selective validation's impact-backend fallbacks.

A configured backend that is not bound on the host (``bazel``) and the removed Pants backend
(``pants``, bh-l9c12c) both degrade to ``native-full`` with a ``fallback_reason``; the removed
one names its removal. ``native-full`` itself is the baseline. git and every fail-closed rule
are real. Regenerate only for an intentional change:
``BH_REGEN_IMPACT_GOLDEN=1 uv run pytest tests/test_selective_validation_impact_golden.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from beadhive import selective_validation
from beadhive.modules.config.contracts import AttestConfig

GOLDEN = Path(__file__).parent / "fixtures" / "impact-bootstrap" / "selective-validation.json"

KEYS = [
    {"name": "guide", "cmd": "just attest-guide"},
    {"name": "unit", "cmd": "just attest-unit"},
    {"name": "stateful", "cmd": "just attest-stateful"},
    {"name": "demos", "cmd": "just attest-demos"},
]

BASE_FILES = {
    "manual/guide.md": "# guide\n",
    "tests/test_unit.py": "def test_unit():\n    pass\n",
    "tests/stateful_fixtures.py": "FIXTURE = 1\n",
    "src/lib.py": "VALUE = 1\n",
}

#: name -> (configured backend, head edits)
SCENARIOS = {
    "removed-pants": ("pants", {"src/lib.py": "VALUE = 2\n"}),
    "unknown-backend": ("bazel", {"src/lib.py": "VALUE = 2\n"}),
    "native-full": ("native-full", {"src/lib.py": "VALUE = 2\n"}),
}


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=golden",
            "-c",
            "user.email=golden@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _change_set(repo: Path, *, edits: dict[str, str]) -> tuple[str, str]:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, BASE_FILES)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _write(repo, edits)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "head")
    return base, _git(repo, "rev-parse", "HEAD")


def _run_scenario(name: str, tmp_path: Path, monkeypatch, capsys) -> dict[str, object]:
    backend, edits = SCENARIOS[name]
    repo = tmp_path / name
    base, head = _change_set(repo, edits=edits)

    attest = AttestConfig.model_validate({"keys": KEYS, "impact": {"backend": backend}})
    monkeypatch.setattr(selective_validation.config, "attest_config", lambda *_args: attest)
    ledger = selective_validation.validation_ledger
    monkeypatch.setattr(ledger, "carry_key_verdict", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        ledger,
        "key_verdict",
        lambda _entry, rev, key, cfg=None: ledger.KeyVerdict(  # noqa: ARG005
            key.name, rev, "cmd-hash", ledger.KeyVerdictState.ABSENT
        ),
    )

    receipts = []
    bind = selective_validation.impact_resolver

    class Recording:
        def __init__(self, resolver):
            self._resolver = resolver

        def resolve(self, *args):
            receipt = self._resolver.resolve(*args)
            receipts.append(receipt)
            return receipt

    monkeypatch.setattr(
        selective_validation,
        "impact_resolver",
        lambda *args, **kwargs: Recording(bind(*args, **kwargs)),
    )
    capsys.readouterr()
    ran: list[str] = []
    rc = selective_validation.run(
        {},
        {},
        base_rev=base,
        head_rev=head,
        repo_path=str(repo),
        runner=lambda cmd: ran.append(cmd) or 0,
    )
    stderr = capsys.readouterr().err
    (receipt,) = receipts
    content = receipt.to_dict()
    content.pop("elapsed_ms")
    return {"exit": rc, "ran": ran, "receipt": content, "stderr": stderr}


def _canonical(value: object) -> str:
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def test_selective_validation_receipts_match_the_pre_plugin_golden(tmp_path, monkeypatch, capsys):
    observed = {
        name: _run_scenario(name, tmp_path, monkeypatch, capsys) for name in sorted(SCENARIOS)
    }
    if os.environ.get("BH_REGEN_IMPACT_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(_canonical(observed), encoding="utf-8")
    assert _canonical(observed) == GOLDEN.read_text(encoding="utf-8")


def test_golden_pins_resolver_choice_and_fallback_reasons():
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    reasons = {name: row["receipt"]["fallback_reason"] for name, row in golden.items()}
    backends = {name: row["receipt"]["backend"] for name, row in golden.items()}

    assert reasons["unknown-backend"] == "bazel: backend not available"
    removed = reasons["removed-pants"]
    assert "the Pants backend and its beadhive-pants plugin were removed" in removed
    assert "falls back to native-full" in removed
    assert set(backends.values()) == {"native-full"}  # every fallback is today's full gate
    assert reasons["native-full"] == ""


@pytest.mark.parametrize("name", ["unknown-backend", "removed-pants"])
def test_unavailable_backend_warning_text_is_unchanged(name):
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert "!!! WARNING: IMPACT RESOLUTION FALLBACK !!!" in golden[name]["stderr"]
    assert f"    {golden[name]['receipt']['fallback_reason']}\n" in golden[name]["stderr"]
