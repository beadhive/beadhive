"""Nothing bh ships prunes a whole repository's worktree records (bh-foutnw): the record of a
deleted folder may be the only place that holds work, so one is dropped at a time, when judged."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOTS = ("src", "packages", "crates", "scripts")
pytestmark = pytest.mark.reads_repo(paths=[f"{root}/**" for root in ROOTS])

ROOT = Path(__file__).resolve().parents[1]
_SKIPPED = {"tests", "target", "__pycache__", "node_modules", ".venv"}
#: a git command line, or the two words as neighbouring arguments
_COMMAND = re.compile(r"""\bgit\b[^\n|;&#`]*\bworktree +prune\b|["']worktree["'], *["']prune["']""")


def _python_calls(text: str):
    """Lines that pass ``worktree`` and ``prune`` as neighbouring arguments or list items.  Read
    from the syntax tree, so that prose about the command does not count."""
    for node in ast.walk(ast.parse(text)):
        items = getattr(node, "elts", None) or getattr(node, "args", None)
        if not isinstance(items, list):
            continue
        words = [item.value if isinstance(item, ast.Constant) else None for item in items]
        if ("worktree", "prune") in zip(words, words[1:], strict=False):
            yield node.lineno


def _broad_prunes(path: Path) -> list[int]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []
    if path.suffix == ".py":
        return list(_python_calls(text))
    return [
        number
        for number, line in enumerate(text.splitlines(), 1)
        if not line.lstrip().startswith(("#", "//")) and _COMMAND.search(line)
    ]


def test_nothing_prunes_a_whole_repository():
    found = [
        f"{path.relative_to(ROOT)}:{line}"
        for root in ROOTS
        for path in sorted((ROOT / root).rglob("*"))
        if path.suffix in {".py", ".sh", ".rs", ""}
        and path.is_file()
        and not _SKIPPED & set(path.relative_to(ROOT).parts)
        for line in _broad_prunes(path)
    ]
    assert found == []


@pytest.mark.parametrize(
    "name, text",
    [
        ("a.py", 'run(["git", "-C", main, "worktree", "prune"])\n'),
        ("a.py", 'self._git(source, "worktree", "prune")\n'),
        ("a.sh", 'git -C "$root" worktree prune\n'),
        ("a.rs", '.args(["worktree", "prune"])\n'),
    ],
)
def test_the_search_finds_each_form(tmp_path, name, text):
    (tmp_path / name).write_text(text)
    assert _broad_prunes(tmp_path / name) == [1]
