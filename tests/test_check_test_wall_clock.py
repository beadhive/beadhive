"""The wall-clock guard fails on a new un-allowlisted sleep (bh-zbn8a)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "check_test_wall_clock.py"
SPEC = importlib.util.spec_from_file_location("check_test_wall_clock", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

EMPTY = ""


def _tree(root: Path, source: str, allowlist: str = EMPTY) -> None:
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_x.py").write_text(source, encoding="utf-8")
    (root / "tests" / "wall_clock_allowlist.toml").write_text(allowlist, encoding="utf-8")


ENTRY = (
    '[[allow]]\npath = "tests/test_x.py"\nanchor = "{anchor}"\nkind = "{kind}"\n'
    'reason = "{reason}"\n'
)


def test_a_new_unallowlisted_sleep_fails(tmp_path: Path) -> None:
    _tree(tmp_path, "import time\n\ndef test_a():\n    time.sleep(0.5)\n")
    errors = MODULE.check(tmp_path)
    assert len(errors) == 1
    assert "tests/test_x.py:4" in errors[0] and "sleep in test_a" in errors[0]


def test_asyncio_and_bare_sleep_fail_but_zero_yield_does_not(tmp_path: Path) -> None:
    source = (
        "import asyncio\nfrom time import sleep\n\n"
        "async def test_a():\n    await asyncio.sleep(0)\n    await asyncio.sleep(0.1)\n"
        "def test_b():\n    sleep(1)\n"
    )
    _tree(tmp_path, source)
    lines = sorted(f.line for f in MODULE.scan(tmp_path))
    assert lines == [6, 8]


def test_measured_duration_assert_fails_but_plain_timestamp_does_not(tmp_path: Path) -> None:
    source = (
        "import time\n\n"
        "def test_a():\n    start = time.monotonic()\n    elapsed = time.monotonic() - start\n"
        "    assert elapsed < 1\n"
        "def test_b():\n    assert time.time() > 0\n"
    )
    _tree(tmp_path, source)
    assert [(f.anchor, f.kind) for f in MODULE.scan(tmp_path)] == [("test_a", "elapsed-assert")]


def test_measured_duration_returned_through_a_runner_and_unpacked_fails(tmp_path: Path) -> None:
    # bh-2dau0: measured in a nested coroutine, returned in a tuple, asserted by the caller.
    source = (
        "import time\n\n"
        "def test_a():\n"
        "    async def action(client):\n"
        "        started = time.monotonic()\n"
        "        reply = await client.get()\n"
        "        elapsed = time.monotonic() - started\n"
        "        return reply, elapsed\n"
        "    reply, elapsed = _exercise(app, action)\n"
        "    assert reply.ok\n"
        "    assert elapsed < 0.25\n"
    )
    _tree(tmp_path, source)
    assert [(f.line, f.anchor) for f in MODULE.scan(tmp_path)] == [(11, "test_a")]


@pytest.mark.parametrize(
    "body",
    [
        "    s = time.monotonic()\n    reply, took = 1, time.monotonic() - s\n",
        "    def measure():\n        return time.monotonic() - 0\n    took = measure()\n",
        "    def measure():\n        return time.monotonic() - 0\n    took = run(measure())\n",
        "    def measure():\n        s = time.monotonic()\n"
        "        return time.monotonic() - s\n    reply, took = run(measure)\n",
    ],
)
def test_measured_duration_is_followed_into_the_asserted_name(tmp_path: Path, body: str) -> None:
    _tree(tmp_path, f"import time\n\ndef test_a():\n{body}    assert took < 1\n")
    assert [f.kind for f in MODULE.scan(tmp_path)] == ["elapsed-assert"]


def test_values_returned_beside_a_duration_are_not_flagged(tmp_path: Path) -> None:
    source = (
        "import time\n\n"
        "def test_a():\n"
        "    def measure():\n"
        "        s = time.monotonic()\n"
        "        return 1, time.monotonic() - s\n"
        "    count, _took = run(measure)\n"
        "    first, second = 2, time.monotonic() - 0\n"
        "    assert count < 2\n"
        "    assert first < 3\n"
        "def test_b():\n"
        "    took = run(measure)\n"
        "    assert took < 1\n"
    )
    _tree(tmp_path, source)
    assert MODULE.scan(tmp_path) == []


def test_sleep_inside_a_child_program_string_is_not_parsed(tmp_path: Path) -> None:
    _tree(tmp_path, 'CODE = "import time; time.sleep(300)"\n')
    assert MODULE.check(tmp_path) == []


def test_a_short_literal_deadline_on_a_child_process_fails(tmp_path: Path) -> None:
    # bh-1ub41g: the frame-bridge restart test as it was. Under load the child was still importing
    # when the 5 s ran out, so the bound failed the test although nothing was wrong.
    source = (
        "import subprocess, sys, textwrap\n\n"
        "def test_restart():\n"
        '    program = textwrap.dedent(f"""\n        import asyncio\n        """)\n'
        "    completed = subprocess.run(\n"
        "        [sys.executable, '-c', program],\n"
        "        check=False,\n"
        "        capture_output=True,\n"
        "        text=True,\n"
        "        timeout=5,\n"
        "    )\n"
        "    assert completed.returncode == 0, completed.stderr\n"
    )
    _tree(tmp_path, source)
    assert [(f.anchor, f.kind) for f in MODULE.scan(tmp_path)] == [
        ("test_restart", "child-deadline")
    ]


@pytest.mark.parametrize(
    ("call", "flagged"),
    [
        ("subprocess.check_output(['x'], timeout=0.5)", True),
        ("launch(['x'], timeout=3)", True),
        ("subprocess.run(['x'])", False),
        ("subprocess.run(['x'], timeout=60)", False),
        ("subprocess.run(['x'], timeout=budget)", False),
        ("other.run(['x'], timeout=1)", False),
    ],
)
def test_only_short_literal_child_deadlines_are_flagged(
    tmp_path: Path, call: str, flagged: bool
) -> None:
    header = "import subprocess\nfrom subprocess import run as launch\n\n"
    _tree(tmp_path, f"{header}def test_a():\n    {call}\n")
    assert [f.kind for f in MODULE.scan(tmp_path)] == (["child-deadline"] if flagged else [])


def test_allowlist_entry_with_reason_accepts_the_finding(tmp_path: Path) -> None:
    entry = ENTRY.format(anchor="test_a", kind="sleep", reason="readiness poll interval")
    _tree(tmp_path, "import time\n\ndef test_a():\n    time.sleep(0.5)\n", entry)
    assert MODULE.check(tmp_path) == []


def test_allowlist_entry_without_reason_is_rejected(tmp_path: Path) -> None:
    entry = ENTRY.format(anchor="test_a", kind="sleep", reason=" ")
    _tree(tmp_path, "import time\n\ndef test_a():\n    time.sleep(0.5)\n", entry)
    assert any("missing reason" in e for e in MODULE.check(tmp_path))


def test_stale_allowlist_entry_fails(tmp_path: Path) -> None:
    entry = ENTRY.format(anchor="test_gone", kind="sleep", reason="was needed")
    _tree(tmp_path, "def test_a():\n    pass\n", entry)
    assert any("stale entry" in e for e in MODULE.check(tmp_path))


def test_perf_marked_tests_are_exempt(tmp_path: Path) -> None:
    source = (
        "import time, pytest\n\n@pytest.mark.perf\ndef test_a():\n"
        "    s = time.monotonic()\n    assert time.monotonic() - s < 1\n"
    )
    _tree(tmp_path, source)
    assert MODULE.check(tmp_path) == []
