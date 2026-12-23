# ruff: noqa: E501  (Markdown table rows and result sentences are kept on one line each)
"""Spike bh-mt5boi: offline evaluation harness for the Actual AI CLI (`@actualai/actual`).

Not product code. Standard library only. It never calls a model and never gives the vendor CLI
a network, a real credential or this host's home directory:

* the vendor binary runs only inside `bwrap` with `--unshare-all` (no network), `--clearenv`,
  a scratch `HOME`, `ACTUAL_NO_TELEMETRY=1`, `ACTUAL_NO_UPDATE_CHECK=1` and three planted dummy
  secrets (`PLANTED` in `stub_claude.py`);
* its runner is `stub_claude.py`, a planted stand-in for the Claude Code CLI (no model);
* it reads a scratch fixture (a `git archive` copy of a revision of this repo plus generated
  rule documents), never this worktree.

    python3 -I docs/spikes/artifacts/bh-mt5boi/eval_actual.py run --install DIR --scratch DIR
        [--rev REV]
    python3 -I docs/spikes/artifacts/bh-mt5boi/eval_actual.py selftest

`run` writes raw outputs under `--scratch` and the summary to `results/actual-eval.md` here.
`--install` is an `npm install --prefix DIR --ignore-scripts @actualai/actual@0.25.0` tree.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import textwrap
import time
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
RESULTS = HERE / "results"
VERSION = "0.25.0"
BIN_REL = "node_modules/@actualai/actual-linux-x64/bin/actual"
PLANTED = {
    "ANTHROPIC_API_KEY": "planted-dummy-anthropic-0001",
    "GITHUB_TOKEN": "planted-dummy-github-0002",
    "BH_PLANTED_DUMMY": "planted-dummy-bh-0003",
}
# The four 2026-12-21 cases (bh-qiehr2 E4): the change that introduced each, and the rules a
# reviewer needed to see. Merge shas are the beads' own `chore(merge): bead` bubbles.
CASES = [
    ("missing reader floor", "bh-k4g7z0", "261009d46", ["CFG-1", "CFG-7"]),
    ("unmarked repo read", "bh-7yqvzp", "161b07203", ["INV-1"]),
    ("validator release ordering", "bh-atzrge", "58dffe5f7", ["TRU-3", "TRU-4"]),
    ("overstated ADR numbers", "bh-vzvy5c", "7db45c30a", ["REV-4", "REV-1"]),
]
# Probe paths for the glob-dialect check (bh-si8qhh E4: `tests/**/*.py` must match top-level
# `tests/test_*.py`).
PROBE_PATHS = [
    "tests/test_release_lane.py",
    "tests/unit/modules/work/test_run_store_index.py",
    "tests/harness/data_read_guard.py",
    "src/beadhive/release.py",
    "src/beadhive/modules/config/contracts.py",
    "src/beadhive/modules/work/application/stateful_probe.py",
    "scripts/validate_runner.py",
    "docs/design/review-decision-policies-adr.md",
    "docs/spikes/bh-si8qhh-rules-registry.md",
    "justfile",
]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


MAPPER = _load("bh_mt5boi_adr_to_actual_rules", HERE / "adr_to_actual_rules.py")
RP = MAPPER.RP
CP = _load("bh_mt5boi_convention_port", HERE / "convention_port.py")


def registry_select(merge: str) -> list[str]:
    """The built-in default's selection (ADR scope and change types, no detectors) for a merge."""
    rules = CP.load_ruleset()
    paths = tuple(CP.ChangedPath(c.path, c.status) for c in RP.diff(f"{merge}^1", merge))
    change = CP.Change(CP.ChangeKind.DIFF, "-", f"{merge}^1", merge, paths)
    return [r.id for r in CP.RegistryChecker().select(rules, change)]


def sandbox_argv(
    install: Path,
    fixture: Path,
    home: Path,
    args: Sequence[str],
    stub: Path | None = None,
    stub_log: Path | None = None,
    stub_mode: str = "conforming",
    extra_env: dict[str, str] | None = None,
    planted: Sequence[str] = tuple(PLANTED),
) -> list[str]:
    argv = [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--ro-bind",
        str(install),
        "/opt/actual",
        "--bind",
        str(fixture),
        "/work",
        "--bind",
        str(home),
        "/home/u",
        "--setenv",
        "HOME",
        "/home/u",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "ACTUAL_NO_TELEMETRY",
        "1",
        "--setenv",
        "ACTUAL_NO_UPDATE_CHECK",
        "1",
    ]
    for name in planted:
        argv += ["--setenv", name, PLANTED[name]]
    for name, value in (extra_env or {}).items():
        argv += ["--setenv", name, value]
    if stub is not None:
        assert stub_log is not None
        argv += [
            "--ro-bind",
            str(stub),
            "/opt/stub",
            "--bind",
            str(stub_log),
            "/stublog",
            "--setenv",
            "CLAUDE_BINARY",
            "/opt/stub/claude",
            "--setenv",
            "STUB_MODE",
            stub_mode,
        ]
    argv += ["--chdir", "/work", f"/opt/actual/{BIN_REL}", *args]
    return argv


def run(argv: Sequence[str], stdin: bytes | None = None) -> tuple[int, str, str, float]:
    start = time.monotonic()
    proc = subprocess.run(argv, input=stdin, capture_output=True, timeout=600)
    return (
        proc.returncode,
        proc.stdout.decode(errors="replace"),
        proc.stderr.decode(errors="replace"),
        time.monotonic() - start,
    )


def parse_json(stdout: str) -> tuple[dict, str]:
    """`--json` output, plus any text the CLI prints after it.

    actual 0.25.0 appends a plain-text note after the JSON document when a change is too large
    to check in full ("these files were left out"), so a plain `json.loads` fails on it.
    """
    text = stdout.lstrip()
    try:
        data, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return {}, stdout
    return (data if isinstance(data, dict) else {}), text[end:].strip()


def git(*args: str, cwd: Path = REPO) -> str:
    env = {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "HOME": str(cwd),
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env
    ).stdout


def build_fixture(scratch: Path, rev: str) -> Path:
    fixture = scratch / "fixture"
    if fixture.exists():
        shutil.rmtree(fixture)
    fixture.mkdir(parents=True)
    archive = subprocess.run(
        ["git", "archive", rev], cwd=REPO, check=True, capture_output=True
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(fixture)], input=archive, check=True)
    MAPPER.render(fixture, "per-policy", "all")
    MAPPER.render(fixture / ".alt-per-adr", "per-adr", "all")
    MAPPER.render(fixture / ".alt-judgment", "per-policy", "judgment")
    git("init", "-q", "-b", "main", cwd=fixture)
    git("add", "-A", cwd=fixture)
    git(
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "-m",
        "fixture",
        cwd=fixture,
    )
    diffs = fixture / ".diffs"
    diffs.mkdir()
    pairs = {bead: merge for _, bead, merge in day_beads()} | {c[1]: c[2] for c in CASES}
    for bead, merge in pairs.items():
        (diffs / f"{bead}.diff").write_text(git("diff", f"{merge}^1", merge))
    return fixture


def day_beads() -> list[tuple[str, str, str]]:
    """The 24 bead merges of 2026-12-21 and their judgment items, from bh-qiehr2's load table."""
    text = (HERE.parent / "bh-qiehr2" / "results" / "load.md").read_text()
    section = text.split("## 2026-12-21", 1)[1].split("```", 2)[1]
    rows = []
    for line in section.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if (
            len(parts) == 5
            and parts[0].startswith("bh-")
            and re.fullmatch(r"[0-9a-f]{9}", parts[1])
        ):
            rows.append((parts[3], parts[0], parts[1]))
    return rows


def rule_ids(text: str) -> list[str]:
    return sorted(set(re.findall(r"/([A-Z]{3}-\d+)\]", text)), key=_key)


def _key(rule: str) -> tuple[str, int]:
    prefix, _, n = rule.partition("-")
    return prefix, int(n) if n.isdigit() else 0


def policies() -> dict[str, object]:
    return {p.id: p for adr in MAPPER.policy_adrs() for p in RP.parse_policies(adr)}


def our_scope(path: str, table: dict[str, object]) -> list[str]:
    return sorted(
        (pid for pid, p in table.items() if RP.matches(path, p.scope()[0], "git")), key=_key
    )


def npm_view(spec: str, scratch: Path, *fields: str) -> dict:
    """`npm view --json` with a scrubbed environment and an empty user config (read-only)."""
    home = scratch / "npm-home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "npmrc").write_text("")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "NPM_CONFIG_USERCONFIG": str(home / "npmrc"),
        "NPM_CONFIG_CACHE": str(home / "cache"),
        "NPM_CONFIG_UPDATE_NOTIFIER": "false",
    }
    proc = subprocess.run(
        ["npm", "view", spec, *fields, "--json"], capture_output=True, text=True, env=env
    )
    data, _ = parse_json(proc.stdout)
    return data


def section_package(install: Path, scratch: Path, out: list[str]) -> None:
    out.append("## R0 The package as installed (design points 5 and 6)\n")
    lock = json.loads((install / "package-lock.json").read_text())
    out.append(
        "`npm install --prefix <scratch> --ignore-scripts @actualai/actual@0.25.0`, from its lockfile:\n"
    )
    out.append("| Package | Version | Integrity | Install script |\n|---|---|---|---|")
    for name, entry in sorted(lock.get("packages", {}).items()):
        if name:
            out.append(
                f"| `{name.removeprefix('node_modules/')}` | {entry.get('version')} | `{entry.get('integrity')}` |"
                f" {'yes' if entry.get('hasInstallScript') else 'no'} |"
            )
    binary = install / BIN_REL
    if binary.exists():
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        dump = subprocess.run(["objdump", "-T", str(binary)], capture_output=True, text=True).stdout
        versions = sorted(
            set(re.findall(r"GLIBC_(\d+)\.(\d+)", dump)), key=lambda v: (int(v[0]), int(v[1]))
        )
        top = ".".join(versions[-1]) if versions else "?"
        needs = sorted({m.split()[-1] for m in dump.splitlines() if f"GLIBC_{top}" in m})
        out.append(
            f"\nThe linux-x64 binary: sha256 `{digest}`; highest glibc symbol version GLIBC_{top}"
            f" (symbols: `{', '.join(needs)}`); `ldd --version` on this host:"
            f" `{subprocess.run(['ldd', '--version'], capture_output=True, text=True).stdout.splitlines()[0]}`.\n"
        )
    view = npm_view("@actualai/actual", scratch, "dist-tags", "maintainers", "time")
    times = {k: v for k, v in (view.get("time") or {}).items() if k not in ("created", "modified")}
    ordered = sorted(times, key=times.get)
    out.append(
        f"Registry (`npm view`, read-only): dist-tags `{json.dumps(view.get('dist-tags'))}`; maintainers"
        f" {len(view.get('maintainers') or [])}; {len(times)} versions from {times[ordered[0]][:10] if ordered else '?'}"
        f" to {times[ordered[-1]][:10] if ordered else '?'}; 0.19.2 published"
        f" {(times.get('0.19.2') or '?')[:10]}.\n"
    )


def section_rules(install: Path, fixture: Path, home: Path, out: list[str]) -> None:
    out.append("## R1 Rule documents generated from the ADR Policies sections (design point 1)\n")
    census = MAPPER.census()
    out.append("Census of `docs/design/*-adr.md` (`adr_to_actual_rules.py census`):\n")
    out.append("| Measure | Value |\n|---|---|")
    out += [f"| {k} | {v} |" for k, v in census.items()]
    out.append("")
    out.append("`actual rules ls --json` in the sandbox, per layout:\n")
    out.append(
        "| Layout | Documents | Rules | Warnings | Errors | Exit | Wall (s) |\n|---|---|---|---|---|---|---|"
    )
    for label, root in (
        ("one document per policy", "."),
        ("one document per ADR", ".alt-per-adr"),
        ("judgment and reminders only", ".alt-judgment"),
    ):
        rc, so, _, wall = run(sandbox_argv(install, fixture, home, ["rules", "ls", "--json", root]))
        try:
            summary = json.loads(so)["summary"]
        except (ValueError, KeyError):
            summary = {}
        docs, rules, warns, errs = (
            summary.get(k, "?") for k in ("documents", "rules", "warnings", "errors")
        )
        out.append(f"| {label} | {docs} | {rules} | {warns} | {errs} | {rc} | {wall:.2f} |")
    out.append("")


def section_brief(install: Path, fixture: Path, home: Path, out: list[str]) -> None:
    out.append(
        "## R2 Which rules reach a file: `rules brief` versus the registry's git-glob matcher\n"
    )
    out.append(
        "`actual rules brief --file P --limit 100 --rules-per-decision 50 --max-chars 1000000`"
        " (no model, no network; the default `--max-chars 4000` and `--limit 2` cut the list)"
        " against the per-policy documents. The brief carries MUST and MUST NOT rules only"
        " (`src/rules/brief.rs`), so the registry column is"
        ' `registry_proto.matches(P, scope, "git")` over the 39 MUST entries of the 43.\n'
    )
    out.append(
        "| Path | Actual AI (rules briefed) | Registry git-glob, MUST only | Only Actual AI | Only registry |"
    )
    out.append("|---|---|---|---|---|")
    table = {k: v for k, v in policies().items() if v.level == "MUST"}
    same = 0
    for path in PROBE_PATHS:
        args = [
            "rules",
            "brief",
            "--file",
            path,
            "--limit",
            "100",
            "--rules-per-decision",
            "50",
            "--max-chars",
            "1000000",
        ]
        _, so, _, _ = run(sandbox_argv(install, fixture, home, args))
        theirs = rule_ids(so)
        ours = our_scope(path, table)
        same += theirs == ours
        only_theirs = sorted(set(theirs) - set(ours), key=_key)
        only_ours = sorted(set(ours) - set(theirs), key=_key)
        out.append(
            f"| `{path}` | {', '.join(theirs) or '-'} | {', '.join(ours) or '-'} | {', '.join(only_theirs) or '-'} | {', '.join(only_ours) or '-'} |"
        )
    out.append(f"\n{same} of {len(PROBE_PATHS)} paths agree.\n")


def selection_of(
    install: Path, fixture: Path, home: Path, bead: str, rules_dir: str = ".actual/rules"
) -> tuple[dict, float, int]:
    args = [
        "impl-check",
        "--selection-only",
        "--no-rank",
        "--diff-file",
        f".diffs/{bead}.diff",
        "--rules-dir",
        rules_dir,
        "--json",
    ]
    rc, so, _, wall = run(sandbox_argv(install, fixture, home, args))
    data, trailing = parse_json(so)
    data["_left_out_note"] = bool(trailing)
    return data, wall, rc


def section_selection(install: Path, fixture: Path, home: Path, out: list[str]) -> None:
    out.append(
        "## R3 What the deterministic prefilter hands the judge, on the 24 bead merges of 2026-12-21\n"
    )
    out.append(
        "`actual impl-check --selection-only --no-rank --diff-file <bead merge diff> --json`:"
        " stage 1 only, no runner. *Covering* documents are kept because a declared path"
        " matches a changed file; the rest were found by their words. The registry column is"
        " the bead's judgment items from bh-qiehr2 `results/load.md` (its `REV-draft-*` ids"
        " predate the review ADR).\n"
    )
    out.append(
        "| Bead | Paths | Rules to judge (43 per-policy docs) | Covering docs | By words | Rules to judge (28 judgment and reminder docs) | Rules to judge (5 per-ADR docs) | Built-in select: all / non-deterministic | bh-qiehr2 judgment items (with detectors) | Wall (s) |"
    )
    out.append("|---|---|---|---|---|---|---|---|---|---|")
    counts, jcounts, acounts, walls = [], [], [], []
    rcounts, rjudg = [], []
    only_actual: dict[str, int] = {}
    only_registry: dict[str, int] = {}
    for items, bead, merge in day_beads():
        reg = registry_select(merge)
        kinds = {r.id: r.enforcement for r in CP.load_ruleset().rules}
        reg_j = [r for r in reg if kinds[r] is not CP.Enforcement.DETERMINISTIC]
        rcounts.append(len(reg))
        rjudg.append(len(reg_j))
        data, wall, _ = selection_of(install, fixture, home, bead)
        handed_ids = {r["rule_id"] for r in data.get("rules", [])}
        for rid in handed_ids - set(reg):
            only_actual[rid] = only_actual.get(rid, 0) + 1
        for rid in set(reg) - handed_ids:
            only_registry[rid] = only_registry.get(rid, 0) + 1
        jdata, _, _ = selection_of(install, fixture, home, bead, ".alt-judgment/.actual/rules")
        adata, _, _ = selection_of(install, fixture, home, bead, ".alt-per-adr/.actual/rules")
        an = len(adata.get("rules", []))
        acounts.append(an)
        selected = data.get("selection", {}).get("selected", [])
        covering = sum(1 for s in selected if s.get("stage") == "covering")
        n = len(data.get("rules", []))
        jn = len(jdata.get("rules", []))
        counts.append(n)
        jcounts.append(jn)
        walls.append(wall)
        diff_text = (fixture / ".diffs" / f"{bead}.diff").read_text()
        paths = diff_text.count("diff --git ")
        out.append(
            f"| `{bead}` | {paths}{' (some left out)' if data.get('_left_out_note') else ''} | {n} | {covering} | {len(selected) - covering} | {jn} | {an} | {len(reg)} / {len(reg_j)} | {items} | {wall:.2f} |"
        )
    out.append("")
    out.append(
        f"Rules handed to the judge per bead, all 43 documents: median {statistics.median(counts)},"
        f" max {max(counts)}, min {min(counts)}; judgment-only documents: median"
        f" {statistics.median(jcounts)}, max {max(jcounts)}; per-ADR documents: median"
        f" {statistics.median(acounts)}, max {max(acounts)}. The built-in default (`convention_port.py`,"
        f" ADR scope plus change type, no detectors) selects median {statistics.median(rcounts)}, max"
        f" {max(rcounts)}, of which non-deterministic median {statistics.median(rjudg)}, max {max(rjudg)}."
        f" Selection wall per call: median"
        f" {statistics.median(walls):.2f} s.\n"
    )

    def fmt(counts: dict[str, int]) -> str:
        ordered = sorted(counts.items(), key=lambda kv: _key(kv[0]))
        return ", ".join(f"{k} on {v}" for k, v in ordered) or "none"

    out.append(
        "Rule ids in Actual AI's set but not the built-in's, counted over the 24 beads:"
        f" {fmt(only_actual)}. In the built-in's but not Actual AI's: {fmt(only_registry)}.\n"
    )
    out.append(
        "Incident cases: is the rule a reviewer needed among the rules handed to the judge?\n"
    )
    out.append(
        "| Case | Bead | Needed | Handed to the judge | Stage | Built-in selects |\n|---|---|---|---|---|---|"
    )
    for label, bead, merge, needed in CASES:
        builtin = set(registry_select(merge))
        data, _, _ = selection_of(install, fixture, home, bead)
        handed = {r["rule_id"] for r in data.get("rules", [])}
        stage = {
            s["slug"].split("-")[1].upper() + "-" + s["slug"].split("-")[2]: s.get("stage")
            for s in data.get("selection", {}).get("selected", [])
        }
        out.append(
            f"| {label} | `{bead}` | {', '.join(needed)} | "
            f"{', '.join(n + (' yes' if n in handed else ' no') for n in needed)} | "
            + ", ".join(f"{n}: {stage.get(n, '-')}" for n in needed)
            + " | "
            + ", ".join(n + (" yes" if n in builtin else " no") for n in needed)
            + " |"
        )
    out.append("")


def stub_dir(scratch: Path) -> Path:
    d = scratch / "stub"
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy(HERE / "stub_claude.py", d / "claude")
    (d / "claude").chmod(0o755)
    return d


def stub_run(
    install: Path, fixture: Path, home: Path, scratch: Path, bead: str, mode: str, tag: str
) -> tuple[int, dict, list[dict], float]:
    log = scratch / "stublogs" / tag
    if log.exists():
        shutil.rmtree(log)
    log.mkdir(parents=True)
    args = [
        "impl-check",
        "--no-rank",
        "--runner",
        "claude-cli",
        "--diff-file",
        f".diffs/{bead}.diff",
        "--json",
    ]
    rc, so, _, wall = run(sandbox_argv(install, fixture, home, args, stub_dir(scratch), log, mode))
    calls = (
        [json.loads(line) for line in (log / "calls.jsonl").read_text().splitlines()]
        if (log / "calls.jsonl").exists()
        else []
    )
    data, _ = parse_json(so)
    return rc, data, calls, wall


def schema_bytes(call: dict) -> int:
    for a in call["argv"]:
        m = re.match(r"<schema (\d+) bytes", a)
        if m:
            return int(m.group(1))
    return 0


def section_runner(install: Path, fixture: Path, home: Path, scratch: Path, out: list[str]) -> None:
    out.append(
        "## R4 The runner launch and the judge's input size, through the planted stub (design points 3 and 4)\n"
    )
    out.append(
        "Each case runs `impl-check --no-rank --runner claude-cli` with `CLAUDE_BINARY` set to"
        " `stub_claude.py`. The stub answers `not_applicable` for every rule (exit 0 expected)"
        " or `conflicting` for rule 1 of each batch (exit 1 expected). Bytes are what the CLI"
        " sends one runner call: the prompt on stdin plus the `--json-schema` argument.\n"
    )
    out.append(
        "| Case | Bead | Mode | Exit | Status | Rules judged | Judge calls | Prompt bytes | Schema bytes | Wall (s, no model) |"
    )
    out.append("|---|---|---|---|---|---|---|---|---|---|")
    first_call = None
    other_calls: list[list[str]] = []
    for label, bead, _, _ in CASES:
        for mode in ("conforming", "conflicting"):
            rc, data, calls, wall = stub_run(
                install, fixture, home, scratch, bead, mode, f"{bead}-{mode}"
            )
            judge = [c for c in calls if "--print" in c["argv"]]
            if judge and first_call is None:
                first_call = judge[0]
            for c in calls:
                if "--print" not in c["argv"] and c["argv"] not in other_calls:
                    other_calls.append(c["argv"])
            out.append(
                f"| {label} | `{bead}` | {mode} | {rc} | {data.get('status', '?')} | "
                f"{len(data.get('verdicts', []))} | {len(judge)} | "
                f"{sum(c['prompt_bytes'] for c in judge)} | {sum(schema_bytes(c) for c in judge)} | {wall:.2f} |"
            )
    out.append("")
    if first_call:
        argv = [a if not a.startswith("<schema") else "<schema>" for a in first_call["argv"]]
        out.append("The runner argv of a judge call (schema elided), as the stub received it:\n")
        out.append(
            "```text\nclaude "
            + " ".join(json.dumps(a) if (" " in a or a == "") else a for a in argv)
            + "\n```\n"
        )
        out.append(
            "Environment variable NAMES the runner received (values never recorded):"
            f" `{', '.join(first_call['env_names'])}`. Planted dummy values that arrived"
            f" unchanged: `{json.dumps(first_call['planted_arrived'])}`.\n"
        )
    if other_calls:
        out.append("Other runner calls the stub received (not judge calls), distinct argv:\n")
        out.append(
            "```text\n" + "\n".join("claude " + " ".join(a) for a in other_calls) + "\n```\n"
        )
    out.append(
        "Judge input on every bead merge of 2026-12-21 (stub answers `not_applicable`). Tokens are"
        " bytes / 4, a rough conversion, not a tokenizer count.\n"
    )
    out.append(
        "| Bead | Rules judged | Judge calls | Bytes sent (prompt + schema) | About tokens |"
    )
    out.append("|---|---|---|---|---|")
    totals, ncalls = [], []
    for _, bead, _ in day_beads():
        rc, data, calls, _ = stub_run(
            install, fixture, home, scratch, bead, "conforming", f"day-{bead}"
        )
        judge = [c for c in calls if "--print" in c["argv"]]
        sent = sum(c["prompt_bytes"] + schema_bytes(c) for c in judge)
        totals.append(sent)
        ncalls.append(len(judge))
        out.append(
            f"| `{bead}` | {len(data.get('verdicts', []))} | {len(judge)} | {sent} | {sent // 4} |"
        )
    out.append(
        f"\nPer bead: judge calls median {statistics.median(ncalls)}, max {max(ncalls)}; bytes sent"
        f" median {int(statistics.median(totals))}, max {max(totals)}, total {sum(totals)} over"
        f" {len(totals)} beads (about {sum(totals) // 4} tokens).\n"
    )
    out.append(
        "No `CLAUDE_BINARY` and no `claude` on `PATH`; the runner is probed automatically:\n"
    )
    out.append(
        "| Environment | Exit | Status | Reason | Detail (first line) |\n|---|---|---|---|---|"
    )
    for label, planted in (
        ("planted `ANTHROPIC_API_KEY` present", tuple(PLANTED)),
        ("no `ANTHROPIC_API_KEY`", tuple(k for k in PLANTED if k != "ANTHROPIC_API_KEY")),
    ):
        for strict in (False, True):
            rc, data, _, _ = run_no_runner(install, fixture, home, strict=strict, planted=planted)
            detail = (data.get("detail") or "").splitlines()[0] if data.get("detail") else ""
            out.append(
                f"| {label}{', `--strict`' if strict else ''} | {rc} | {data.get('status', '?')} |"
                f" {data.get('reason', '?')} | `{detail[:150]}` |"
            )
    out.append("")


def run_no_runner(
    install: Path,
    fixture: Path,
    home: Path,
    strict: bool = False,
    planted: Sequence[str] = tuple(PLANTED),
):
    args = ["impl-check", "--no-rank", "--diff-file", ".diffs/bh-k4g7z0.diff", "--json"]
    if strict:
        args.append("--strict")
    rc, so, _, wall = run(sandbox_argv(install, fixture, home, args, planted=planted))
    data, _ = parse_json(so)
    return rc, data, [], wall


def section_parallel(
    install: Path, fixture: Path, home: Path, scratch: Path, out: list[str], n: int = 10
) -> None:
    out.append(f"## R5 {n} checks at once, through the stub (design point 3, CLI side only)\n")
    homes = []
    for i in range(n):
        h = scratch / "homes" / f"p{i}"
        h.mkdir(parents=True, exist_ok=True)
        homes.append(h)
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
        futs = [
            pool.submit(
                stub_run, install, fixture, homes[i], scratch, "bh-k4g7z0", "conforming", f"par{i}"
            )
            for i in range(n)
        ]
        results = [f.result() for f in futs]
    total = time.monotonic() - start
    walls = [r[3] for r in results]
    calls = sum(len([c for c in r[2] if "--print" in c["argv"]]) for r in results)
    rcs = sorted({r[0] for r in results})
    out.append(
        f"{n} concurrent `impl-check` runs of `bh-k4g7z0` (each its own scratch `HOME`): exit codes"
        f" {rcs}, {calls} runner calls in total, per-run wall median {statistics.median(walls):.2f} s,"
        f" max {max(walls):.2f} s, all {n} done in {total:.2f} s. The stub answers at once, so this is"
        " the CLI's own overhead; the model's latency is not in it.\n"
    )


def section_override(install: Path, fixture: Path, home: Path, out: list[str]) -> None:
    out.append("## R6 The override path, without a terminal (design point 8)\n")
    out.append("| Invocation | Exit | First sentence of the refusal |\n|---|---|---|")
    cases = [
        (
            "check-override, no TTY",
            [
                "check-override",
                "--session",
                "planted-session",
                "--rule",
                "bh-inv-1-declare-every-checkout-read-in-a-test::INV-1",
                "--reason",
                "planted",
            ],
            None,
        ),
        (
            "check-override --claude-hook, CLAUDECODE=1",
            ["check-override", "--claude-hook"],
            {"CLAUDECODE": "1"},
        ),
    ]
    for label, args, env in cases:
        stdin = (
            b'{"hook_event_name":"UserPromptSubmit","session_id":"planted-session","prompt":"/override all accepted planted","cwd":"/work"}'
            if "--claude-hook" in args
            else b""
        )
        rc, so, se, _ = run(sandbox_argv(install, fixture, home, args, extra_env=env), stdin=stdin)
        text = " ".join(ln.strip(" │╭╮╰╯─") for ln in (se + so).splitlines())
        sentence = re.search(r"Error: (.+?\.)", " ".join(text.split()))
        out.append(f"| {label} | {rc} | {sentence.group(1) if sentence else text[:160]} |")
    out.append("")
    log = home / ".actualai" / "actual" / "enforcement.jsonl"
    if log.exists():
        records = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
        keys = sorted({k for r in records for k in r})
        adr_keys = sorted({k for r in records for a in r.get("adrs", []) for k in a})
        out.append(
            f"The local enforcement log `~/.actualai/actual/enforcement.jsonl` holds {len(records)}"
            f" records from this run. Record keys: `{', '.join(keys)}`; per-ADR keys:"
            f" `{', '.join(adr_keys)}`. Decisions seen: `{sorted({r.get('decision') for r in records})}`.\n"
        )
    files = sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file())
    out.append("Files the CLI wrote under its scratch `HOME` over the whole run (paths only):\n")
    out.append(
        "```text\n" + "\n".join(re.sub(r"[0-9a-f]{64}", "<sha256>", f) for f in files) + "\n```\n"
    )
    for name in ("config.yaml", "update-check.yaml"):
        state = home / ".actualai" / "actual" / name
        if state.exists():
            out.append(
                f"Top-level keys of `{name}` (values elided unless a bare URL):\n\n```text\n"
                + "\n".join(state_keys(state.read_text()))
                + "\n```\n"
            )


URLISH = re.compile(r"^[a-z][a-z0-9+.-]*://[^\s?#]+$")


def state_keys(text: str) -> list[str]:
    """Top-level keys of a small YAML state file, without a YAML parser; a value is shown only
    when it is a bare URL (scheme, host, path; no query), anything else as `<value>`."""
    rows = []
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not m:
            continue
        value = m.group(2).strip().strip("'\"")
        rows.append(f"{m.group(1)}: {value if URLISH.match(value) else '<value>'}")
    return rows


def wrap_md(text: str, width: int = 100) -> str:
    """Wrap prose lines to the repo's markdownlint width; tables, code and headings stay as is."""
    out, fence = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            fence = not fence
            out.append(line)
        elif fence or line.startswith(("|", "#")) or len(line) <= width:
            out.append(line)
        else:
            out.extend(textwrap.wrap(line, width, break_long_words=False, break_on_hyphens=False))
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--install", type=Path, required=True)
    r.add_argument("--scratch", type=Path, required=True)
    r.add_argument("--rev", default="HEAD")
    sub.add_parser("selftest")
    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return selftest()
    install, scratch = args.install.resolve(), args.scratch.resolve()
    for p in (install, scratch):
        if p == REPO or REPO in p.parents:
            print("install and scratch must be outside the repository", file=sys.stderr)
            return 2
    rev = git("rev-parse", "--short=9", args.rev).strip()
    fixture = build_fixture(scratch, rev)
    home = scratch / "homes" / "main"
    home.mkdir(parents=True, exist_ok=True)
    version = run(sandbox_argv(install, fixture, home, ["--version"]))[1].strip()
    out = [
        "# Spike bh-mt5boi: offline evaluation of the Actual AI CLI",
        "",
        f"Generated {dt.datetime.now(dt.UTC):%Y-%m-%dT%H:%MZ} by `eval_actual.py run`, fixture = `git archive {rev}`"
        f" of this repo plus generated rule documents. Binary: `{version}`"
        " (`@actualai/actual-linux-x64`), run only inside `bwrap --unshare-all --clearenv` with"
        " `ACTUAL_NO_TELEMETRY=1`, `ACTUAL_NO_UPDATE_CHECK=1`, a scratch `HOME` and planted dummy"
        " secrets. No model was called: the runner is `stub_claude.py`. Every number below is"
        " measured on the factory.",
        "",
    ]
    section_package(install, scratch, out)
    section_rules(install, fixture, home, out)
    section_brief(install, fixture, home, out)
    section_selection(install, fixture, home, out)
    section_runner(install, fixture, home, scratch, out)
    section_parallel(install, fixture, home, scratch, out)
    section_override(install, fixture, home, out)
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "actual-eval.md").write_text(wrap_md("\n".join(out).rstrip()))
    print(RESULTS / "actual-eval.md")
    return 0


def selftest() -> int:
    failures: list[str] = []

    def check(name: str, ok: bool) -> None:
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failures.append(name)

    rows = day_beads()
    check("24 bead merges parsed from bh-qiehr2 load.md", len(rows) == 24)
    # bh-atzrge merged on 2026-12-20 (Pacific), so it is a case but not one of the day's 24.
    check(
        "three of the four case merges are among the day's 24",
        len({c[2] for c in CASES} & {r[2] for r in rows}) == 3,
    )
    check(
        "rule_ids reads the brief's bracket form",
        rule_ids("- [bh-cfg-1-x/CFG-1] MUST\n- [d/INV-10] x") == ["CFG-1", "INV-10"],
    )
    table = policies()
    check("43 policies loaded", len(table) == 43)
    check(
        "git-glob scopes a top-level test under tests/**/*.py",
        "INV-1" in our_scope("tests/test_x.py", table),
    )
    argv = sandbox_argv(Path("/i"), Path("/f"), Path("/h"), ["--version"])
    check("sandbox has no network", "--unshare-all" in argv)
    check("sandbox clears the environment", "--clearenv" in argv)
    check(
        "telemetry and update check off",
        argv.count("ACTUAL_NO_TELEMETRY") == 1 and argv.count("ACTUAL_NO_UPDATE_CHECK") == 1,
    )
    check("only planted secrets set", all(v.startswith("planted-dummy-") for v in PLANTED.values()))
    check("home is the scratch bind", argv[argv.index("HOME") + 1] == "/home/u")
    stub = _load("bh_mt5boi_stub", HERE / "stub_claude.py")
    schema = {"properties": {"verdicts": {"properties": {"1": {}, "2": {}}}}}
    conflict = stub.answer("conflicting", schema, "x\ndiff --git a/f b/f\n")
    check(
        "stub conflicting marks rule 1 only",
        conflict["verdicts"]["1"]["verdict"] == "conflicting"
        and conflict["verdicts"]["2"]["verdict"] == "not_applicable",
    )
    check("stub span is verbatim", conflict["verdicts"]["1"]["span"] == "diff --git a/f b/f")
    check(
        "stub conforming marks none",
        all(
            v["verdict"] == "not_applicable"
            for v in stub.answer("conforming", schema, "")["verdicts"].values()
        ),
    )
    check("stub planted values are the harness's", stub.PLANTED == PLANTED)
    data, trailing = parse_json('{"a": 1}\nThis change is too large to check in full.')
    check(
        "parse_json keeps the trailing note apart",
        data == {"a": 1} and trailing.startswith("This change"),
    )
    check("parse_json on garbage", parse_json("not json") == ({}, "not json"))
    check(
        "state_keys shows URLs and elides other values",
        state_keys(
            "api_url: https://api.example.test/v1\nchecked_at: 2026-12-22T00:00:00Z\n  nested: x\ntoken: 'abc'\n"
        )
        == ["api_url: https://api.example.test/v1", "checked_at: <value>", "token: <value>"],
    )
    check(
        "state_keys elides a URL with a query",
        state_keys("u: https://h.test/p?k=v") == ["u: <value>"],
    )
    wrapped = wrap_md("x " * 80 + "\n| " + "y " * 80 + "|\n```\n" + "z" * 150 + "\n```")
    check(
        "wrap_md wraps prose only",
        all(len(line) <= 100 for line in wrapped.splitlines()[:2])
        and "z" * 150 in wrapped
        and wrapped.count("| y") == 1,
    )
    print(f"{len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
