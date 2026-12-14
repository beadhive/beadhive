"""THROWAWAY spike artifact (bh-dv4eo): convert the tree's test durations into pytest-split's format.

Not product code; nothing on main imports it. The source is the checked-in
``tests/harness/test_durations.json`` (``{"tests": {"<classname>::<name>": seconds}}``), which
``scripts/refresh_test_durations.py`` regenerates from the FACTORY's validation JUnit reports (the
median per test over the newest full-lane reports). pytest-split wants ``{"<nodeid>": seconds}``.

A JUnit key maps back to a node id by the inverse of ``harness.duration_order.junit_key``: the
module is the leading lowercase segments of the classname (``duration_order.module_of_key``),
dots become slashes plus ``.py``, and the capitalised segments that follow are the classes. A key
whose module file does not exist in the tree is dropped (pytest-split then gives that test the
mean duration). Prints the mapped/total counts so the job log states the coverage.

Usage: python3 split_durations.py <test_durations.json> <out.json>
"""

# ruff: noqa: E501

from __future__ import annotations

import json
import sys
from pathlib import Path


def nodeid(key: str, exists=Path.is_file) -> str | None:
    classname, sep, name = key.partition("::")
    if not sep:
        return None
    segments = classname.split(".")
    module: list[str] = []
    for segment in segments:
        if segment[:1].isupper():
            break
        module.append(segment)
    classes = segments[len(module) :]
    path = "/".join(module) + ".py"
    if not module or not exists(Path(path)):
        return None
    return "::".join([path, *classes, name])


def main(argv: list[str]) -> int:
    source, target = Path(argv[1]), Path(argv[2])
    tests = json.loads(source.read_text(encoding="utf-8"))["tests"]
    out: dict[str, float] = {}
    for key, seconds in tests.items():
        node = nodeid(key)
        if node is not None:
            out[node] = float(seconds)
    target.write_text(json.dumps(out, sort_keys=True), encoding="utf-8")
    total = sum(out.values())
    print(
        f"split_durations: mapped {len(out)} of {len(tests)} keys ({total:.0f} s recorded) -> {target}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
