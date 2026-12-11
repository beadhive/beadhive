"""Every shipped Python source file compiles with SyntaxWarning promoted to an error."""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.reads_repo(paths=["src/**", "packages/**"])
def test_src_and_packages_compile_without_syntax_warning() -> None:
    files = sorted(p for top in ("src", "packages") for p in (ROOT / top).rglob("*.py"))
    assert len(files) > 100, "scan found suspiciously few files"
    failures: list[str] = []
    for path in files:
        source = path.read_bytes()
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            try:
                compile(source, str(path), "exec", dont_inherit=True)
            except (SyntaxWarning, SyntaxError) as exc:
                failures.append(f"{path.relative_to(ROOT)}: {exc}")
    assert not failures, "\n".join(failures)
