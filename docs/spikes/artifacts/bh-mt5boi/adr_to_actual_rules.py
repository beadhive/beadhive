"""Spike bh-mt5boi prototype: render our ADR `## Policies` entries as Actual AI rule documents.

Not product code. Standard library only. Reads `docs/design/*-adr.md`; writes only under the
`--out` directory you pass (a scratch copy, never this worktree's `.actual/`).

    uv run python docs/spikes/artifacts/bh-mt5boi/adr_to_actual_rules.py render --out DIR
        [--layout per-policy|per-adr] [--include all|judgment|deterministic]
    uv run python docs/spikes/artifacts/bh-mt5boi/adr_to_actual_rules.py census
    uv run python docs/spikes/artifacts/bh-mt5boi/adr_to_actual_rules.py selftest

Design point 1 of the spike: can the long ADRs under `docs/design/` map to `.actual/rules/`
without moving them? The rule documents the vendor CLI reads are generated files; the ADR stays
the source of truth, and each document names it in `metadata.actual.source` with a digest.

The ADR parser is the sibling spike's (`bh-si8qhh/registry_proto.py`, `parse_policies`), loaded
by path so both spikes count the same entries.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import re
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
DESIGN = REPO / "docs" / "design"


def _load_registry_proto():
    path = HERE.parent / "bh-si8qhh" / "registry_proto.py"
    spec = importlib.util.spec_from_file_location("bh_si8qhh_registry_proto", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RP = _load_registry_proto()

# Our change types have no counterpart in a rule document's scope (paths and languages only).
CHANGE_WORDS = {"A": "add", "M": "modify", "T": "modify", "D": "delete", "R": "move"}


def policy_adrs(design: Path = DESIGN) -> list[Path]:
    return sorted(p for p in design.glob("*-adr.md") if "## Policies" in p.read_text().splitlines())


def sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def statement_body(policy) -> tuple[str, str]:
    """Split `MUST: text` into the level keyword and the text, as the vendor parser does."""
    text = policy.fields.get("statement", "").strip()
    m = re.match(r"^(MUST NOT|MUST|SHOULD NOT|SHOULD|MAY)\s*:\s*(.*)$", text)
    if not m:
        return policy.level or "MUST", text
    return m.group(1), m.group(2)


def is_withdrawn(policy) -> bool:
    return "withdrawn" in policy.fields.get("level", "").lower() or policy.title.lower().startswith(
        "withdrawn"
    )


def yaml_quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_doc(name: str, title: str, adr: Path, policies: Sequence, repo: Path = REPO) -> str:
    paths: list[str] = []
    changes: set[str] = set()
    for policy in policies:
        globs, statuses = policy.scope()
        for glob in globs:
            if glob not in paths:
                paths.append(glob)
        changes |= {CHANGE_WORDS[s] for s in statuses}
    rel = adr.relative_to(repo).as_posix() if adr.is_relative_to(repo) else adr.name
    lines = [
        "---",
        "version: 2",
        f"name: {name}",
        f"description: {yaml_quote(title)}",
        "metadata:",
        "  actual:",
        f"    adr_id: {yaml_quote(adr.stem + '#' + ','.join(p.id for p in policies))}",
        "    status: accepted",
        "    source:",
        "      origin: local",
        f"      path: {rel}",
        f"      digest: {sha256(adr)}",
        "  scope:",
        "    root: .",
        "    paths:",
        *[f"      - {yaml_quote(p)}" for p in paths],
        "---",
        "",
        f"# {title}",
        "",
        "Scope: applies to "
        + ", ".join(f"`{p}`" for p in paths)
        + f" (our change types: {', '.join(sorted(changes)) or 'none'}; the vendor scope has no "
        "change type).",
        "",
        "### Rules",
        "",
    ]
    for policy in policies:
        level, body = statement_body(policy)
        lines.append(f"- **{policy.id}** {level}: {body}")
    lines.append("")
    return "\n".join(lines)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48].strip("-")


def select(policies: Sequence, include: str) -> list:
    out = []
    for policy in policies:
        if is_withdrawn(policy):
            continue
        kind, _, _ = policy.enforcement()
        deterministic = kind == "repo-policy"
        if include == "judgment" and deterministic:
            continue
        if include == "deterministic" and not deterministic:
            continue
        out.append(policy)
    return out


def render(out: Path, layout: str, include: str, design: Path = DESIGN) -> list[Path]:
    rules_dir = out / ".actual" / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for adr in policy_adrs(design):
        policies = select(RP.parse_policies(adr), include)
        if not policies:
            continue
        if layout == "per-adr":
            title = adr.read_text().splitlines()[0].lstrip("# ").strip()
            name = f"bh-{slug(adr.stem)}"
            groups = [(name, title, policies)]
        else:
            groups = [
                (f"bh-{p.id.lower()}-{slug(p.title)}", f"{p.id} {p.title}", [p]) for p in policies
            ]
        for name, title, members in groups:
            path = rules_dir / f"{name}.md"
            path.write_text(render_doc(name, title, adr, members, design.parents[1]))
            written.append(path)
    return written


# --- census: how much of docs/design is in a loadable shape -------------------------------------

NORMATIVE = re.compile(r"\b(MUST NOT|MUST|SHOULD NOT|SHOULD|SHALL)\b")
# The same words in any case: ordinary prose ("we must", "should"), not RFC 2119 keywords. Counted
# so that the uppercase figure is not read as "the prose ADRs state almost no obligations".
NORMATIVE_ANY_CASE = re.compile(NORMATIVE.pattern, re.IGNORECASE)
AMENDMENT = re.compile(r"^#{2,4} .*\bAmendment\b", re.IGNORECASE)


def census(design: Path = DESIGN) -> dict[str, int]:
    adrs = sorted(design.glob("*-adr.md"))
    with_policies = policy_adrs(design)
    entries = [p for adr in with_policies for p in RP.parse_policies(adr)]
    kinds = {"repo-policy": 0, "attest": 0, "reminder": 0, "": 0}
    for policy in entries:
        kinds[policy.enforcement()[0]] += 1
    lines = [len(a.read_text().splitlines()) for a in adrs]
    amended = [a for a in adrs if any(AMENDMENT.match(line) for line in a.read_text().splitlines())]
    prose = [a for a in adrs if a not in with_policies]
    prose_normative = sum(len(NORMATIVE.findall(a.read_text())) for a in prose)
    prose_any_case = sum(len(NORMATIVE_ANY_CASE.findall(a.read_text())) for a in prose)
    return {
        "adrs": len(adrs),
        "adrs_with_policies": len(with_policies),
        "policy_entries": len(entries),
        "withdrawn": sum(1 for p in entries if is_withdrawn(p)),
        "deterministic": kinds["repo-policy"],
        "attest": kinds["attest"],
        "reminder": kinds["reminder"],
        "unclassified": kinds[""],
        "entries_with_findings": sum(1 for p in entries if p.findings),
        "lines_median": sorted(lines)[len(lines) // 2] if lines else 0,
        "lines_max": max(lines) if lines else 0,
        "adrs_with_amendment_heading": len(amended),
        "prose_adrs": len(prose),
        "prose_normative_keywords": prose_normative,
        "prose_normative_words_any_case": prose_any_case,
    }


# --- selftest ------------------------------------------------------------------------------------

SAMPLE = """# ADR: Sample

**Status:** Proposed

## Policies

### ABC-1 First rule

- **level:** MUST
- **statement:** MUST: do the first thing.
- **scope:** paths `tests/**/*.py`, `src/x.py`; changes `add`, `modify`
- **enforcement:** review-attestation item
- **evidence:** `none`

### ABC-2 Second rule

- **level:** SHOULD
- **statement:** SHOULD: do the second thing.
- **scope:** paths `docs/**`; changes `delete`
- **enforcement:** repo-policy test `tests/test_x.py`
- **evidence:** `none`

## Decision

Done.
"""


def selftest() -> int:
    failures: list[str] = []

    def check(name: str, ok: bool) -> None:
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failures.append(name)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        design = root / "docs" / "design"
        design.mkdir(parents=True)
        (design / "sample-adr.md").write_text(SAMPLE)
        (design / "prose-adr.md").write_text(
            "# ADR: Prose\n\nWe MUST do x and SHOULD do y; we must also do z.\n"
        )
        out = root / "out"
        per_policy = render(out, "per-policy", "all", design)
        check("per-policy renders one document per entry", len(per_policy) == 2)
        first = (out / ".actual" / "rules" / "bh-abc-1-first-rule.md").read_text()
        check("rule line keeps the id and level", "- **ABC-1** MUST: do the first thing." in first)
        check("scope globs carried", '- "tests/**/*.py"' in first and '- "src/x.py"' in first)
        check("source path points at docs/design", "path: docs/design/sample-adr.md" in first)
        check("change types noted, not scoped", "our change types: add, modify" in first)
        out2 = root / "out2"
        judgment = render(out2, "per-policy", "judgment", design)
        check("judgment filter drops the repo-policy test", len(judgment) == 1)
        out3 = root / "out3"
        per_adr = render(out3, "per-adr", "all", design)
        text = per_adr[0].read_text()
        check("per-adr unions the scopes", '- "docs/**"' in text and '- "src/x.py"' in text)
        check("per-adr keeps both rules", "**ABC-1**" in text and "**ABC-2**" in text)
        c = census(design)
        check(
            "census counts",
            c["adrs"] == 2 and c["adrs_with_policies"] == 1 and c["policy_entries"] == 2,
        )
        check("census prose keywords, uppercase only", c["prose_normative_keywords"] == 2)
        check("census prose words, any case", c["prose_normative_words_any_case"] == 3)
        check("census kinds", c["deterministic"] == 1 and c["attest"] == 1)
    print(f"{len(failures)} failures")
    return 1 if failures else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--layout", choices=("per-policy", "per-adr"), default="per-policy")
    r.add_argument("--include", choices=("all", "judgment", "deterministic"), default="all")
    sub.add_parser("census")
    sub.add_parser("selftest")
    args = parser.parse_args(argv)
    if args.cmd == "render":
        out = args.out.resolve()
        if out == REPO or REPO in out.parents:
            print(
                "refusing to write inside the repository; pass a scratch directory", file=sys.stderr
            )
            return 2
        for path in render(out, args.layout, args.include):
            print(path.relative_to(out))
        return 0
    if args.cmd == "census":
        for key, value in census().items():
            print(f"{key}: {value}")
        return 0
    return selftest()


if __name__ == "__main__":
    raise SystemExit(main())
