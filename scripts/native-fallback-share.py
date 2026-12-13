#!/usr/bin/env python3
"""Report the native fallback share (Rust ADR Decision 9, rule 5; bh-fveysw).

The fallback share is the migration's progress KPI: the share of work that falls back to Python.
This prints both halves side by side:

* the STATIC share: operations that are not native-owned over all operations, from
  ``tests/oracle/native-owned.json`` and the latest wire release's operation catalog (the same
  inputs ``crates/beadhive/build.rs`` compiles in);
* the INVOCATION share: ``delegated / (native + delegated)`` over the per-invocation log the shim
  writes when the counter is on (``BH_NATIVE_COUNTER=1``), per operation and overall.

The log is ``<home>/native/invocations.log`` (and its rotated ``.1``), one tab-separated line per
invocation: ``1``, unix seconds, ``native|delegated``, operation, reason. ``<home>`` is
``$BH_HOME``, else the legacy ``$WS_HOME``, else ``~/.beadhive``, as the shim resolves it.
Read each BH_HOME in use with ``--home`` (the log is per home, and rotation keeps about 8 MiB).

The counter is on for a home when ``<home>/native/counter.on`` exists, unless ``BH_NATIVE_COUNTER``
overrides it (``1/true/yes/on`` on, ``0/false/no/off`` off).

SCOPE: the log counts only the ``bh`` entry through the Rust shim, in processes where the switch
was on. It excludes the launcher and the other entry names, and rotation without a lock can lose a
few lines under heavy concurrency. The buckets ``--version``, ``help`` and ``unrecognised`` are not
catalog operations: the overall share is shown both with them (the total) and over catalog
operations only.

``python3 scripts/native-fallback-share.py [--home DIR | --log FILE] [--root DIR] [--json]``

Exit 0 with a report; exit 1 when the log is missing or holds no valid line (a counter that
cannot be read is a failure, never an empty 0%). Malformed lines are skipped and counted.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_NAME = Path("native") / "invocations.log"
#: Counted per invocation but not catalog operations (see counter.rs ``operation_of``).
BUCKETS = frozenset({"--version", "help", "unrecognised"})
SCOPE = (
    "scope: counts only the `bh` entry through the Rust shim, in processes where the counter "
    "switch was on; excludes the launcher and the other 4 entry names"
)


def bh_home(env: dict[str, str]) -> Path:
    """``$BH_HOME``, else ``$WS_HOME`` (leading ``~`` expanded), else ``~/.beadhive``."""
    for name in ("BH_HOME", "WS_HOME"):
        if env.get(name):
            return Path(env[name]).expanduser()
    return Path.home() / ".beadhive"


def parse_lines(texts: list[str]) -> tuple[dict[str, Counter], int, tuple[int, int] | None]:
    """Per-operation ``Counter(native=, delegated=)``, the malformed-line count and the
    ``(first, last)`` unix seconds seen (``None`` with no valid line)."""
    per_op: dict[str, Counter] = {}
    bad = 0
    span: tuple[int, int] | None = None
    for text in texts:
        for line in text.splitlines():
            fields = line.split("\t")
            if (
                len(fields) != 5
                or fields[0] != "1"
                or not fields[1].isdigit()
                or fields[2] not in ("native", "delegated")
                or not fields[3]
            ):
                bad += 1
                continue
            per_op.setdefault(fields[3], Counter())[fields[2]] += 1
            at = int(fields[1])
            span = (at, at) if span is None else (min(span[0], at), max(span[1], at))
    return per_op, bad, span


def static_share(root: Path) -> tuple[int, int] | None:
    """``(native-owned, total)`` operations, or ``None`` when the repo inputs are absent."""
    try:
        latest = json.loads((root / "docs/schemas/wire/index.json").read_text())["latest"]
        catalog = json.loads(
            (root / f"docs/schemas/wire/v{latest}/operation-catalog-v1.json").read_text()
        )
        owned = json.loads((root / "tests/oracle/native-owned.json").read_text())["native"]
    except (OSError, ValueError, KeyError):
        return None
    return len(owned), len(catalog["operations"])


def report(
    per_op: dict[str, Counter],
    bad: int,
    static: tuple[int, int] | None,
    span: tuple[int, int] | None = None,
) -> dict:
    native = sum(c["native"] for c in per_op.values())
    delegated = sum(c["delegated"] for c in per_op.values())
    total = native + delegated
    cat = [c for op, c in per_op.items() if op not in BUCKETS]
    cat_native = sum(c["native"] for c in cat)
    cat_delegated = sum(c["delegated"] for c in cat)
    cat_total = cat_native + cat_delegated
    out: dict = {
        "invocations": total,
        "native": native,
        "delegated": delegated,
        "invocation_fallback_share": delegated / total,
        "catalog_invocations": cat_total,
        "catalog_delegated": cat_delegated,
        "catalog_fallback_share": cat_delegated / cat_total if cat_total else None,
        "first_at": span[0] if span else None,
        "last_at": span[1] if span else None,
        "malformed_lines": bad,
        "operations": {
            op: {
                "native": c["native"],
                "delegated": c["delegated"],
                "fallback_share": c["delegated"] / (c["native"] + c["delegated"]),
            }
            for op, c in sorted(per_op.items())
        },
        "static_fallback_share": None,
    }
    if static:
        owned, ops = static
        out["static_fallback_share"] = (ops - owned) / ops
        out["static"] = {"operations": ops, "native_owned": owned}
    return out


def _utc(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def render(data: dict) -> str:
    rows = [f"{'operation':<32} {'native':>8} {'delegated':>10} {'fallback':>9}"]
    for op, c in data["operations"].items():
        rows.append(f"{op:<32} {c['native']:>8} {c['delegated']:>10} {c['fallback_share']:>8.1%}")
    rows.append("")
    if data["first_at"] is not None:
        rows.append(f"span: {_utc(data['first_at'])} .. {_utc(data['last_at'])}")
    rows.append(
        f"invocation fallback share: {data['invocation_fallback_share']:.1%} "
        f"({data['delegated']} of {data['invocations']} invocations delegated, "
        "including --version/help/unrecognised)"
    )
    if data["catalog_fallback_share"] is None:
        rows.append("catalog-operation share:   n/a (no catalog operation invoked)")
    else:
        rows.append(
            f"catalog-operation share:   {data['catalog_fallback_share']:.1%} "
            f"({data['catalog_delegated']} of {data['catalog_invocations']} "
            "catalog-operation invocations delegated)"
        )
    if data["static_fallback_share"] is None:
        rows.append("static fallback share:     unavailable (no repo inputs under --root)")
    else:
        s = data["static"]
        rows.append(
            f"static fallback share:     {data['static_fallback_share']:.1%} "
            f"({s['operations'] - s['native_owned']} of {s['operations']} "
            "operations not native-owned)"
        )
    if data["malformed_lines"]:
        rows.append(f"skipped {data['malformed_lines']} malformed line(s)")
    rows.append(SCOPE)
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    where = p.add_mutually_exclusive_group()
    where.add_argument(
        "--home", type=Path, help="the BH_HOME to read (default: resolved from the environment)"
    )
    where.add_argument("--log", type=Path, help="read this log file instead")
    p.add_argument("--root", type=Path, default=ROOT, help="repository root for the static share")
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = p.parse_args(argv)
    log = args.log or (args.home or bh_home(dict(os.environ))) / LOG_NAME
    texts = []
    for path in (log.with_name(log.name + ".1"), log):
        try:
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
        except FileNotFoundError:
            continue
        except OSError as exc:
            print(f"error: cannot read {path}: {exc}", file=sys.stderr)
            return 1
    if not texts:
        print(
            f"error: no counter log at {log} "
            "(is <home>/native/counter.on present, or BH_NATIVE_COUNTER=1 set?)",
            file=sys.stderr,
        )
        return 1
    per_op, bad, span = parse_lines(texts)
    if not per_op:
        print(f"error: {log} holds no valid invocation line", file=sys.stderr)
        return 1
    data = report(per_op, bad, static_share(args.root), span)
    print(json.dumps(data, indent=2) if args.json else render(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
