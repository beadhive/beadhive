"""Python's side of the `--json` conformance test (`tests/wire_conformance.rs`, bh-j2yucg).

Prints ONE JSON document on stdout: edge-case values encoded by CPython's own `json.dumps` in
the three layouts bh's `--json` output uses, plus envelopes built and printed by the real
`beadhive.jsonout.envelope` / `jsonout.emit`. The Rust test parses each text with
`beadhive::wire::parse`, re-encodes it with `beadhive::wire::Dumps`, and requires the same
bytes; for an envelope it also builds the envelope natively from the payload.

The values are planted and deterministic (a seeded PRNG for the float sweep); nothing is read
from the checkout, the host or the network. Run from the repository root:

    uv run --frozen python crates/beadhive/tests/fixtures/wire_conformance.py
"""

from __future__ import annotations

import contextlib
import io
import json
import random
import sys

from beadhive import jsonout

# The layouts, as `json.dumps` keyword arguments. Names match `beadhive::wire::Dumps`.
STYLES = {
    "COMPACT": {},
    "JSONOUT": {"indent": 2},
    "INDENT2_UTF8": {"indent": 2, "ensure_ascii": False},
}


def floats() -> list[float]:
    """Repr edge cases, then a seeded sweep across the exponent range."""
    fixed = [
        0.0, -0.0, 0.1, 0.5, 1.0, -1.0, 1 / 3, 2 / 3, 100.0, 12345.678,
        1e-4, 1e-5, 1.5e-7, 9.999e-5, 1e15, 1e16, 9999999999999998.0, 1e21, 1e22, 1e100,
        123e-20, 5e-324, 2.2250738585072014e-308, 1.7976931348623157e308,
        123456789012345678.0, 0.30000000000000004,
    ]  # fmt: skip
    rng = random.Random(20261211)
    sweep = [rng.uniform(-1.0, 1.0) * 10.0 ** rng.randint(-30, 30) for _ in range(400)]
    sweep += [rng.uniform(0, 2**53) for _ in range(50)]
    # Exact halfway values between two 16- or 17-digit shortest candidates: repr rounds the
    # last digit to even, where Rust's own shortest form rounds it up.
    sweep += [2.0**49 + rng.randrange(2**49) + rng.choice([0.25, 0.75]) for _ in range(200)]
    sweep += [float(rng.randrange(2**53, 2**70)) for _ in range(100)]
    return fixed + sweep


def values() -> dict[str, object]:
    controls = "".join(chr(c) for c in range(0x20)) + "\x7f"
    return {
        "strings": [
            "plain ascii",
            'quote " backslash \\ slash /',
            controls,
            "latin-1 é ü ß",
            "bmp — ✓ → ‘’ \u2028 \u2029 \ufeff",
            "astral 😀 𝄞 \U0010ffff",
            "",
        ],
        "integers": [0, -1, 1, 2**31, 2**53 + 1, 2**63 - 1, -(2**63), 2**64 - 1],
        "floats": floats(),
        "literals": [True, False, None],
        "nesting": {"empty_list": [], "empty_dict": {}, "deep": [[[{}]], {"a": [[]]}]},
        # Insertion order, deliberately not sorted, with non-ASCII keys.
        "order": {"zeta": 1, "alpha": 2, "é": 3, "Ω": 4, "": 5, "mid": {"b": 1, "a": 2}},
        "hook": {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "## AGF — Agentic Git Flow\n\n- **x** → `bh`\n",
            }
        },
    }


def emitted(payload: dict[str, object]) -> str:
    """What `jsonout.emit` writes to stdout."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        jsonout.emit(payload)
    return buf.getvalue()


def main() -> None:
    cases = []
    for name, value in values().items():
        for style, kwargs in STYLES.items():
            cases.append(
                {"name": f"{name}/{style}", "style": style, "text": json.dumps(value, **kwargs)}
            )
    whole = values()
    for style, kwargs in STYLES.items():
        cases.append({"name": f"all/{style}", "style": style, "text": json.dumps(whole, **kwargs)})

    envelopes = []
    for command, version, payload in [
        (
            "setup check",
            jsonout.SETUP_CHECK_SCHEMA,
            {"ok": True, "checks": [{"name": "uv", "ok": True}]},
        ),
        ("doctor", jsonout.DOCTOR_SCHEMA, {"warnings": ["é —"], "score": 0.75, "empty": {}}),
        # A payload key named like an envelope key keeps the envelope's position.
        ("hive ready", jsonout.HIVE_READY_SCHEMA, {"command": "shadowed", "ready": False}),
        ("hive onboard", jsonout.HIVE_ONBOARD_SCHEMA, values()),
    ]:
        envelopes.append(
            {
                "command": command,
                "schema_version": version,
                "payload": json.dumps(payload),
                "stdout": emitted(jsonout.envelope(command, version, payload)),
            }
        )

    json.dump(
        {"python": sys.version.split()[0], "cases": cases, "envelopes": envelopes},
        sys.stdout,
    )


if __name__ == "__main__":
    main()
