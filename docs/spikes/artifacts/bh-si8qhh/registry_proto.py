"""Spike bh-si8qhh prototype: load a two-layer rules registry and plan a change against it.

Not product code. Standard library only; reads git and files, writes nothing but stdout.

    uv run python docs/spikes/artifacts/bh-si8qhh/registry_proto.py rules --adr-root DIR...
    uv run python docs/spikes/artifacts/bh-si8qhh/registry_proto.py plan BASE HEAD --adr-root DIR
    uv run python docs/spikes/artifacts/bh-si8qhh/registry_proto.py replay --adr-root DIR...
    uv run python docs/spikes/artifacts/bh-si8qhh/registry_proto.py classify BASE HEAD
        --adr-root DIR
    uv run python docs/spikes/artifacts/bh-si8qhh/registry_proto.py dialects [REV] --adr-root DIR
    uv run python docs/spikes/artifacts/bh-si8qhh/registry_proto.py selftest

`--adr-root` lists directories searched in order for each ADR the repo layer names (the policy
ADRs are not on main yet; the spike reads them from their bead worktrees, read-only).

What it demonstrates:
  * the ADR `## Policies` format is loadable, and where its free text is not precise enough;
  * org + repo layers merge by rule id, tighten-only;
  * change classes come from the impact resolver's own diff (`git diff-tree --no-renames
    --raw`), with an exact move derived from a D and an A of one blob (never the null or the
    empty blob, never a blob deleted or added more than once; `selftest` covers the cases);
  * one plan per change: the repo-policy key's fixed tests, the probe's change-dependent tests,
    review-attestation items and reminders;
  * the replay of the finish-only reds of December 2026 through that plan.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import re
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
# The tree the spike was written against (`main` when it started); `dialects` counts files here.
BASE_REV = "37ae810a7"

# Enforcement strength tiers. A repo layer may raise a rule's tier, never lower it. The three
# deterministic placements share a tier: each fails the check phase.
TIER = {"reminder": 0, "attest": 1, "precheck": 2, "probe": 2, "repo-policy": 2}
LEVELS = ("SHOULD", "MUST")
PHASE_OF = {
    "repo-policy": "check",
    "probe": "check",
    "precheck": "check",
    "attest": "review",
    "reminder": "claim",
}
ADR_ENFORCEMENT = {
    "repo-policy test": "repo-policy",
    "review-attestation item": "attest",
    "reminder": "reminder",
}
STATUS_OF_CHANGE = {"add": {"A"}, "modify": {"M", "T"}, "delete": {"D"}, "any": set("AMDTR")}


# --- globs -------------------------------------------------------------------------------------


def gitglob(pattern: str) -> re.Pattern[str]:
    """Git-glob: `**/` zero or more directories, `/**` everything below, `*` within a segment."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches(path: str, patterns: Iterable[str], dialect: str = "git") -> bool:
    if dialect == "fnmatch":  # bh's attest selectors and the probe manifest: `*` crosses `/`
        return any(fnmatch.fnmatchcase(path, p) for p in patterns)
    return any(gitglob(p).match(path) for p in patterns)


# --- ADR Policies sections ---------------------------------------------------------------------

FIELD = re.compile(r"^- \*\*(?P<name>[a-z]+):\*\* ?(?P<value>.*)$")
TICKS = re.compile(r"`([^`]+)`")


@dataclass
class AdrPolicy:
    id: str
    title: str
    adr: str
    fields: dict[str, str]
    findings: list[str] = field(default_factory=list)

    @property
    def level(self) -> str:
        return self.fields.get("level", "").split()[0] if self.fields.get("level") else ""

    def scope(self) -> tuple[list[str], set[str]]:
        text = self.fields.get("scope", "")
        paths_part, _, changes_part = text.partition("changes")
        paths = TICKS.findall(paths_part)
        changes = TICKS.findall(changes_part) or re.findall(
            r"\b(add|modify|delete|any)\b", changes_part
        )
        statuses = set().union(*(STATUS_OF_CHANGE.get(c, set()) for c in changes))
        return paths, statuses

    def enforcement(self) -> tuple[str, list[str], list[str]]:
        text = self.fields.get("enforcement", "")
        kind = next((v for k, v in ADR_ENFORCEMENT.items() if text.startswith(k)), "")
        primary, _, backstop = text.partition("backstop")
        return kind, TICKS.findall(primary), TICKS.findall(backstop)


def parse_policies(path: Path) -> list[AdrPolicy]:
    lines = path.read_text().splitlines()
    try:
        start = lines.index("## Policies")
    except ValueError:
        return []
    policies: list[AdrPolicy] = []
    current: AdrPolicy | None = None
    last = ""
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        if line.startswith("### "):
            ident, _, title = line[4:].partition(" ")
            current = AdrPolicy(id=ident, title=title, adr=str(path), fields={})
            policies.append(current)
            last = ""
            continue
        if current is None:
            continue
        m = FIELD.match(line)
        if m:
            last = m["name"]
            current.fields[last] = m["value"].strip()
        elif last and line.startswith(" ") and line.strip():
            current.fields[last] += " " + line.strip()
    for policy in policies:
        _lint(policy)
    return policies


def _lint(policy: AdrPolicy) -> None:
    """What a strict loader would refuse or warn about (spike Evidence E7)."""
    for name in ("level", "statement", "scope", "enforcement", "evidence"):
        if name not in policy.fields:
            policy.findings.append(f"missing field {name!r}")
    kind, primary, _ = policy.enforcement()
    if not kind:
        policy.findings.append("enforcement class not one of the three")
    if kind == "repo-policy":
        tests = [p for p in primary if p.endswith(".py") or "::" in p]
        if not tests:
            policy.findings.append("repo-policy test names no .py path")
        for test in tests:
            file = test.split("::")[0]
            if "/" not in file:
                policy.findings.append(f"test {test!r} has no directory (free text resolves it)")
            elif not file.startswith("tests/"):
                policy.findings.append(f"primary check {file!r} is not a selectable test module")
    paths, statuses = policy.scope()
    if not paths:
        policy.findings.append("scope names no path glob")
    if not statuses:
        policy.findings.append("scope names no change type")
    for glob in paths:
        if any("**" in seg and seg != "**" for seg in glob.split("/")):
            policy.findings.append(f"glob {glob!r} uses ** outside a whole segment")
    if '"' in policy.fields.get("statement", ""):
        policy.findings.append("statement contains a double quote")


# --- layers ------------------------------------------------------------------------------------


@dataclass
class Rule:
    id: str
    layer: str
    enforce: str
    on: list[str]
    level: str = ""
    statement: str = ""
    tests: list[str] = field(default_factory=list)
    adr: str = ""
    adr_scope: tuple[list[str], set[str]] | None = None
    evidence: str = ""


def _find_adr(rel: str, roots: Sequence[Path]) -> Path | None:
    for root in roots:
        candidate = root / rel
        if candidate.is_file():
            return candidate
    return None


def _toml_block(path: Path) -> str:
    """The first ```toml fenced block of a Markdown file (the drafts are kept as Markdown)."""
    match = re.search(r"^```toml\n(.*?)^```$", path.read_text(), re.S | re.M)
    if match is None:
        raise ValueError(f"{path}: no toml block")
    return match.group(1)


def load(roots: Sequence[Path]) -> tuple[dict, dict[str, Rule], list[str], list[str]]:
    org = tomllib.loads(_toml_block(HERE / "registry.org.md"))
    repo = tomllib.loads(_toml_block(HERE / "registry.repo.md"))
    findings: list[str] = []
    sources: list[str] = []
    adr_policies: dict[str, AdrPolicy] = {}
    for rel in repo["sources"]["adrs"]:
        found = _find_adr(rel, roots)
        if found is None:
            findings.append(f"ADR {rel} not found under any --adr-root")
            continue
        digest = hashlib.sha256(found.read_bytes()).hexdigest()[:12]
        sources.append(f"{rel} sha256:{digest} from {found}")
        for policy in parse_policies(found):
            adr_policies[policy.id] = policy
            findings.extend(f"{policy.id}: {f}" for f in policy.findings)

    classes: dict[str, dict] = {}
    for layer in (org, repo):
        for cls in layer.get("class", []):
            prev = classes.get(cls["id"])
            if prev and layer is repo:  # repo may widen an org class, never narrow it
                missing = set(prev["paths"]) - set(cls["paths"])
                if missing:
                    findings.append(f"class {cls['id']}: repo layer drops org paths {missing}")
                cls = {**cls, "paths": sorted(set(prev["paths"]) | set(cls["paths"]))}
            classes[cls["id"]] = {**cls, "layer": layer["layer"]}

    rules: dict[str, Rule] = {}
    for layer in (org, repo):
        for raw in layer.get("rule", []):
            rule = Rule(
                id=raw["id"],
                layer=layer["layer"],
                enforce=raw["enforce"],
                on=list(raw.get("on", [])),
                level=raw.get("level", ""),
                statement=raw.get("statement", ""),
                tests=list(raw.get("tests", [])),
                evidence=raw.get("evidence", ""),
            )
            if raw.get("source") == "adr":
                policy = adr_policies.get(rule.id)
                if policy is None:
                    findings.append(f"{rule.id}: source=adr but no ADR entry was loaded")
                else:
                    rule.level = policy.level
                    rule.statement = policy.fields.get("statement", "")
                    rule.adr = policy.adr
                    rule.adr_scope = policy.scope()
                    rule.evidence = policy.fields.get("evidence", "")
                    kind, _, _ = policy.enforcement()
                    if kind and TIER[rule.enforce] < TIER[kind]:
                        findings.append(
                            f"{rule.id}: registry enforces {rule.enforce!r}, weaker "
                            f"than the ADR's {kind!r}"
                        )
            prev = rules.get(rule.id)
            if prev is not None:
                if TIER[rule.enforce] < TIER[prev.enforce]:
                    findings.append(
                        f"{rule.id}: repo layer loosens {prev.enforce} -> "
                        f"{rule.enforce}; refused, org value kept"
                    )
                    continue
                if (
                    rule.level
                    and prev.level
                    and LEVELS.index(rule.level) < LEVELS.index(prev.level)
                ):
                    findings.append(f"{rule.id}: repo layer lowers level; refused")
                    continue
            rules[rule.id] = rule
    for rule in rules.values():
        for cls in rule.on:
            if cls not in classes:
                findings.append(f"{rule.id}: class {cls!r} is not bound by any layer")
        if rule.enforce == "repo-policy":
            for test in rule.tests:
                if test.split("::")[0] not in repo["keys"]["repo-policy"]["tests"]:
                    findings.append(
                        f"{rule.id}: {test} is not in the repo-policy key's tests "
                        "(ratchet: add it, or record why not)"
                    )
    model = {"org": org, "repo": repo, "classes": classes, "adr": adr_policies}
    return model, rules, findings, sources


# --- changes -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    path: str
    status: str  # A M D T, or R for an exact move (reported on the new path)
    old_path: str = ""


# A null id is the "no blob" side of an add or a delete; the empty blob is shared by every empty
# file. Neither identifies a file, so neither may pair a move (SHA-1 and SHA-256 forms).
NULL_BLOBS = {"0" * 40, "0" * 64}
EMPTY_BLOBS = {
    "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
    "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813",
}

RawEntry = tuple[str, str, str, str]  # status, path, old blob, new blob


def raw_diff(base: str, head: str, repo: Path = REPO) -> list[RawEntry]:
    """The impact resolver's diff (`--no-renames`), with blob ids (`--raw`)."""
    out = subprocess.run(
        ["git", "diff-tree", "-r", "-z", "--raw", "--no-renames", base, head],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    fields = out.split("\0")
    raw: list[RawEntry] = []
    for meta, path in zip(fields[0::2], fields[1::2], strict=False):
        if not meta.startswith(":"):
            continue
        _mode_old, _mode_new, old, new, status = meta[1:].split(" ")
        raw.append((status[0], path, old, new))
    return raw


def pair_moves(raw: Sequence[RawEntry]) -> list[Change]:
    """Derive an exact move (`R`) from one `D` and one `A` of the same blob; keep the rest.

    A blob pairs only when it identifies one file: not a null or empty blob, deleted exactly
    once and added exactly once. Anything else stays a plain `D` and a plain `A`, so an
    ambiguous pairing can only make a change look less like a move, never hide a deletion.
    """
    deletes = Counter(old for status, _path, old, _new in raw if status == "D")
    adds = Counter(new for status, _path, _old, new in raw if status == "A")

    def pairable(blob: str) -> bool:
        return (
            blob not in NULL_BLOBS
            and blob not in EMPTY_BLOBS
            and deletes[blob] == 1
            and adds[blob] == 1
        )

    deleted = {old: path for status, path, old, _new in raw if status == "D" and pairable(old)}
    changes: list[Change] = []
    moved_from: set[str] = set()
    for status, path, _old, new in raw:
        if status == "A" and new in deleted:
            moved_from.add(deleted[new])
            changes.append(Change(path, "R", deleted[new]))
        elif status != "D":
            changes.append(Change(path, status))
    changes.extend(
        Change(path, "D")
        for status, path, _old, _new in raw
        if status == "D" and path not in moved_from
    )
    return changes


def diff(base: str, head: str, repo: Path = REPO) -> list[Change]:
    """The impact resolver's diff, plus exact moves paired by blob id."""
    return pair_moves(raw_diff(base, head, repo))


def present(rev: str, paths: Iterable[str]) -> set[str]:
    paths = list(paths)
    if not paths:
        return set()
    out = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", rev, "--", *paths],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return set(out.splitlines())


# --- plan --------------------------------------------------------------------------------------


@dataclass
class Plan:
    key_selected: bool
    key_tests: list[str]
    probe_tests: list[str]
    fired: dict[str, list[str]]  # enforce -> rule ids
    classes: dict[str, list[str]]  # class -> paths
    adr_scope_fired: dict[str, tuple[bool, bool]]  # rule -> (git dialect, fnmatch dialect)


def plan(model: dict, rules: dict[str, Rule], changes: Sequence[Change], head: str) -> Plan:
    repo = model["repo"]
    hit: dict[str, list[str]] = {}
    for cls_id, cls in model["classes"].items():
        paths = [
            c.path
            for c in changes
            if c.status in cls["status"]
            and (
                matches(c.path, cls["paths"]) or (c.old_path and matches(c.old_path, cls["paths"]))
            )
        ]
        if paths:
            hit[cls_id] = paths
    fired: dict[str, list[str]] = {}
    adr_scope: dict[str, tuple[bool, bool]] = {}
    for rule in rules.values():
        if any(cls in hit for cls in rule.on):
            fired.setdefault(rule.enforce, []).append(rule.id)
        if rule.adr_scope:
            globs, statuses = rule.adr_scope
            in_scope = [
                c.path
                for c in changes
                if c.status in statuses or (c.status == "R" and statuses & {"A", "D"})
            ]
            adr_scope[rule.id] = (
                any(matches(p, globs) for p in in_scope),
                any(matches(p, globs, "fnmatch") for p in in_scope),
            )
    key = repo["keys"]["repo-policy"]
    key_selected = any(matches(c.path, key["selectors"]) for c in changes)
    probe = repo["probe"]
    wanted = [
        c.path
        for c in changes
        if c.status in {"A", "M", "R"}
        and matches(c.path, probe["tests"])
        and not matches(c.path, probe["exclude"])
    ]
    at_head = present(head, wanted)
    return Plan(
        key_selected=key_selected,
        key_tests=list(key["tests"]) if key_selected else [],
        probe_tests=sorted(p for p in wanted if p in at_head),
        fired={k: sorted(v) for k, v in fired.items()},
        classes=hit,
        adr_scope_fired=adr_scope,
    )


def current_probe(changes: Sequence[Change], head: str) -> list[str]:
    """Today's probe selection (tests/stateful_probe.toml at main, bh's own select())."""
    sys.path.insert(0, str(REPO / "src"))
    from beadhive.modules.work.application import stateful_probe as sp

    manifest = sp.parse_manifest((REPO / "tests/stateful_probe.toml").read_text())
    changed = [c.path for c in changes]
    candidates = {*changed, *(t for g in manifest.policy for t in g.tests)}
    at_head = present(head, candidates)
    return list(sp.select(manifest, changed, lambda p: p in at_head).tests)


# --- replay ------------------------------------------------------------------------------------

# Finish-only reds since 2026-12-01 whose cause is a policy class. `commits` introduced the
# defect (found with git log -S / --diff-filter=A, spike Method M4); `failing` is the test the
# fix bead names. Each commit is diffed against its first parent. bh-jur4jg.4 is a guard false
# positive plus a Hypothesis cache read fixed in the test, not an INV-1 violation (INV ADR, the
# INV-1 note); it is replayed because the probe runs its new modules under the same guard.
INCIDENTS = [
    (
        "bh-jur4jg.4",
        ["bd1b8be4b", "f550b9826"],
        ["tests/test_doctor_run_store_index.py", "tests/unit/modules/work/test_run_store_index.py"],
    ),
    ("bh-00n4zk.4", ["f9d43339a"], ["tests/test_validate_leg_seed.py"]),
    ("bh-ecvn5w.5", ["6b52049c3"], ["tests/test_release_lane.py"]),
    ("bh-qxzifj.4", ["991d43078"], ["tests/test_fleet_reader_guard.py"]),
    (
        "bh-0c2k1i.5",
        ["6a5284b8f", "4bce2f647"],
        ["tests/test_attest_rust_key.py", "tests/test_rust_check_subset.py"],
    ),
    ("bh-rcpr76.5", ["0b0e2c2fd"], ["tests/test_private_path_policy.py"]),
    ("bh-zs258m.3", ["206a89099"], ["tests/test_private_path_policy.py"]),
    (
        "bh-4xir9s.3",
        ["a5b8c1a95"],
        [
            "tests/test_private_path_policy.py",
            "tests/test_config_partition.py",
            "tests/test_fleet_reader_guard.py",
        ],
    ),
    ("bh-923n9y.3", ["47fcf95b6"], ["tests/test_validation_router.py"]),
    ("bh-or9z8t.5", ["443458fe9"], ["tests/test_channel_toolchain_policy.py"]),
    ("bh-3rag90.6", ["04ec66b5b"], ["tests/test_release_smoke_offline.py"]),
    (
        "bh-7qo3ir.3",
        ["97d99df5b", "978f2efcf"],
        ["tests/test_validate_legs.py", "tests/test_validate_dispatch_workflow.py"],
    ),
    ("bh-55z75u.3", ["d4991f832"], ["tests/test_validation_uv_reclaim.py"]),
    ("bh-eetg8k.4", ["6fd4de987"], ["tests/test_plugin_process_host.py"]),
    ("bh-glo8e3.6", ["76ec6cb38"], ["tests/test_bd_cli_boundary.py"]),
]


def replay(model: dict, rules: dict[str, Rule]) -> None:
    caught: Counter[str] = Counter(
        dict.fromkeys(
            ["today's probe", "proposed key", "proposed probe", "proposed key or probe"], 0
        )
    )
    rows = 0
    print(
        "bead | commits | failing module | today's probe | proposed: key | proposed: probe |"
        " rules fired (enforce: ids)"
    )
    for bead, commits, failing in INCIDENTS:
        # Each introducing commit is the change a leaf's check/submit would have seen; a module
        # counts as caught when any of them selects it (presence is judged at that commit).
        today: set[str] = set()
        key_tests: set[str] = set()
        probe_tests: set[str] = set()
        fired: dict[str, set[str]] = {}
        for commit in commits:
            changes = diff(f"{commit}^", commit)
            p = plan(model, rules, changes, commit)
            today.update(current_probe(changes, commit))
            key_tests.update(p.key_tests)
            probe_tests.update(p.probe_tests)
            for enforce, ids in p.fired.items():
                fired.setdefault(enforce, set()).update(ids)
        text = "; ".join(f"{k}: {','.join(sorted(v))}" for k, v in sorted(fired.items()))
        for module in failing:
            print(
                f"{bead} | {','.join(commits)} | {module} | "
                f"{'yes' if module in today else 'no'} | "
                f"{'yes' if module in key_tests else 'no'} | "
                f"{'yes' if module in probe_tests else 'no'} | {text}"
            )
        # A bead is caught when at least one of its failing modules is selected: one red
        # module fails the phase.
        failing_set = set(failing)
        caught["today's probe"] += bool(failing_set & today)
        caught["proposed key"] += bool(failing_set & key_tests)
        caught["proposed probe"] += bool(failing_set & probe_tests)
        caught["proposed key or probe"] += bool(failing_set & (key_tests | probe_tests))
        rows += len(failing)
    print(f"\n# beads replayed: {len(INCIDENTS)}; rows (failing modules): {rows}")
    for name, count in caught.items():
        print(f"# beads with a failing module selected by {name}: {count} of {len(INCIDENTS)}")


def dialects(model: dict, rev: str = BASE_REV) -> None:
    """For every ADR scope glob: tracked files it matches as git-glob vs as bh's fnmatch."""
    files = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", rev],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    print(f"glob | rules | files (git-glob) | files (fnmatch) | at {rev}")
    by_glob: dict[str, list[str]] = {}
    for policy in model["adr"].values():
        for glob in policy.scope()[0]:
            by_glob.setdefault(glob, []).append(policy.id)
    for glob, ids in sorted(by_glob.items()):
        git_n = sum(1 for f in files if matches(f, [glob]))
        fn_n = sum(1 for f in files if matches(f, [glob], "fnmatch"))
        flag = "" if git_n == fn_n else "  <- differs"
        print(f"{glob} | {','.join(sorted(set(ids)))} | {git_n} | {fn_n}{flag}")


def classify(model: dict, rules: dict[str, Rule], base: str, head: str) -> None:
    """One change's classification and plan, summarised (the deletion replay of Evidence E4)."""
    changes = diff(base, head)
    raw = raw_diff(base, head)
    counts = Counter(status for status, *_ in raw)
    print(f"change {base}..{head}")
    print("raw --no-renames statuses: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    derived = Counter(c.status for c in changes)
    print("after move pairing: " + ", ".join(f"{k} {v}" for k, v in sorted(derived.items())))
    for c in changes:
        if c.status == "R":
            print(f"  R {c.old_path} -> {c.path}")
    for c in changes:
        if c.status == "D":
            print(f"  D {c.path}")
    result = plan(model, rules, changes, head)
    print("classes hit: " + ", ".join(f"{k} ({len(v)})" for k, v in sorted(result.classes.items())))
    for enforce, ids in sorted(result.fired.items()):
        print(f"fired {enforce} ({PHASE_OF[enforce]}): {', '.join(ids)}")
    print(f"repo-policy key selected: {result.key_selected}")
    print(f"probe test modules: {len(result.probe_tests)}")


def selftest() -> int:
    """Move pairing on synthetic diffs: the cases a real loader must get right."""
    b1, b2, b3 = "1" * 40, "2" * 40, "3" * 40
    null, empty = "0" * 40, "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    cases: list[tuple[str, list[RawEntry], list[Change]]] = [
        (
            "one move and one plain delete (the 2 R / 0 D regression)",
            [("D", "a", b1, null), ("D", "b", b2, null), ("A", "c", null, b1)],
            [Change("c", "R", "a"), Change("b", "D")],
        ),
        (
            "empty files never pair",
            [("D", "a", empty, null), ("A", "b", null, empty)],
            [Change("b", "A"), Change("a", "D")],
        ),
        (
            "a blob deleted twice is ambiguous",
            [("D", "a", b1, null), ("D", "b", b1, null), ("A", "c", null, b1)],
            [Change("c", "A"), Change("a", "D"), Change("b", "D")],
        ),
        (
            "a blob added twice is ambiguous",
            [("D", "a", b1, null), ("A", "b", null, b1), ("A", "c", null, b1)],
            [Change("b", "A"), Change("c", "A"), Change("a", "D")],
        ),
        (
            "modify and type change pass through",
            [("M", "a", b1, b2), ("T", "b", b2, b3)],
            [Change("a", "M"), Change("b", "T")],
        ),
    ]
    failed = 0
    for name, raw, want in cases:
        got = pair_moves(raw)
        ok = got == want
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {[(c.status, c.path, c.old_path) for c in got]}")
    print(f"{len(cases) - failed} of {len(cases)} cases pass")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--adr-root", action="append", type=Path, default=[])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("rules")
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("base")
    p_plan.add_argument("head")
    sub.add_parser("replay")
    p_classify = sub.add_parser("classify")
    p_classify.add_argument("base")
    p_classify.add_argument("head")
    p_dialects = sub.add_parser("dialects")
    p_dialects.add_argument("rev", nargs="?", default=BASE_REV)
    sub.add_parser("selftest")
    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return selftest()
    roots = [*args.adr_root, REPO]
    model, rules, findings, sources = load(roots)
    for source in sources:
        print(f"# source {source}")
    if args.cmd == "rules":
        print("id | layer | level | enforce | phase | on | tests | evidence")
        for rule in sorted(rules.values(), key=lambda r: r.id):
            print(
                f"{rule.id} | {rule.layer} | {rule.level or '-'} | {rule.enforce} | "
                f"{PHASE_OF[rule.enforce]} | {','.join(rule.on)} | "
                f"{','.join(rule.tests) or '-'} | {rule.evidence or '-'}"
            )
        print("\n# loader findings")
        for finding in findings:
            print(f"- {finding}")
    elif args.cmd == "plan":
        result = plan(model, rules, diff(args.base, args.head), args.head)
        print(result)
    elif args.cmd == "dialects":
        dialects(model, args.rev)
    elif args.cmd == "classify":
        classify(model, rules, args.base, args.head)
    else:
        replay(model, rules)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
