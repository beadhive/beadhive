# ruff: noqa: E501  (spike prototype: long literal rows kept on one line)
"""Spike bh-mt5boi prototype: a convention-check port, its built-in default, and an adapter sketch.

Not product code, never imported by `src/`. Standard library only.

    python3 -I docs/spikes/artifacts/bh-mt5boi/convention_port.py plan BASE HEAD
    python3 -I docs/spikes/artifacts/bh-mt5boi/convention_port.py selftest

The port's contract: a rule set (the registry, loaded from the integration base) and a change (a
plan or a diff) go in; one verdict per applicable rule comes out. It has no vendor vocabulary.

* `RegistryChecker` is the built-in default: deterministic, no model, no network. It selects
  rules by the registry's git-glob scopes and change types, briefs a path the same way, and
  answers a deterministic rule from the verdict ledger. It leaves every judgment rule
  `not_checked` with the answerer the attestation record needs.
* `ActualCliAdapter` is a sketch of the optional adapter: how a port call becomes one
  `actual impl-check --json` invocation and how its JSON maps back. `selftest` exercises only the
  mapping, on a recorded output shape and on synthetic ones; nothing here runs the vendor CLI.

Trust rules the types encode (from the attestation spike, bh-qiehr2 E5 and E7):

* a verdict from a non-deterministic checker is advisory (`Verdict.advisory`): it can be shown
  to the reviewer next to an attestation item, and never answers one;
* `not_checked` is never green: a checker that could not run says so per rule.
* an adapter's report covers exactly the built-in's selection: verdicts on other rules are
  dropped, selected rules it did not judge and output it could not parse are `not_checked`.
* nothing unjudged or unparsed is green: an adapter report is green only for an exit-0 run whose
  output is within the input budget and is exactly one JSON object with known keys, status
  `conforming` and a known green verdict on every selected rule (`ActualCliAdapter.from_output`;
  the selftest sweeps exit codes by output shapes).
* a plan that declares no paths is `not_checked` on every rule, for every checker
  (`no_paths_plan_report`).
"""

from __future__ import annotations

import argparse
import enum
import hashlib
import importlib.util
import json
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

HERE = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


RP = _load("bh_si8qhh_registry_proto", HERE.parent / "bh-si8qhh" / "registry_proto.py")
MAPPER = _load("bh_mt5boi_adr_to_actual_rules", HERE / "adr_to_actual_rules.py")


# --- the port: data ------------------------------------------------------------------------------


class ChangeKind(enum.StrEnum):
    PLAN = "plan"
    DIFF = "diff"


@dataclass(frozen=True)
class ChangedPath:
    path: str
    status: str  # A, M, D, T, or the derived R (exact move), as the registry's classifier emits


@dataclass(frozen=True)
class Change:
    """What is checked. A diff names its trees; a plan names the paths and change types it declares."""

    kind: ChangeKind
    bead: str
    base_tree: str
    head_tree: str | None  # None for a plan
    paths: tuple[ChangedPath, ...]
    text: str = ""  # the unified diff or the plan text; adapters may need it, the default does not

    def digest(self) -> str:
        """Every field length-prefixed, so no two different changes share an encoding (a NUL or a
        tab inside a field cannot shift a boundary). A plan's absent head tree is encoded apart
        from an empty one."""
        h = hashlib.sha256()

        def put(value: str | None) -> None:
            if value is None:
                h.update(b"-")
                return
            data = value.encode()
            h.update(b"+" + len(data).to_bytes(8, "big") + data)

        for part in (self.kind, self.bead, self.base_tree, self.head_tree, self.text):
            put(part)
        h.update(len(self.paths).to_bytes(8, "big"))
        for p in self.paths:
            put(p.status)
            put(p.path)
        return "sha256:" + h.hexdigest()


class Level(enum.StrEnum):
    MUST = "MUST"
    SHOULD = "SHOULD"


class Enforcement(enum.StrEnum):
    DETERMINISTIC = "repo-policy"  # a test or a check script decides
    ATTEST = "attest"  # a review-attestation item
    REMINDER = "reminder"


@dataclass(frozen=True)
class Rule:
    id: str  # the ADR policy id, e.g. CFG-1; stable, never reused
    level: Level
    statement: str
    paths: tuple[str, ...]  # git-glob, the registry's one dialect (bh-si8qhh E4)
    statuses: frozenset[str]
    enforcement: Enforcement
    source: str  # the ADR file the rule comes from


@dataclass(frozen=True)
class RuleSet:
    rules: tuple[Rule, ...]
    digest: str  # over the loaded definitions; the attestation record pins it (A4)

    def by_id(self) -> dict[str, Rule]:
        return {r.id: r for r in self.rules}


class Outcome(enum.StrEnum):
    MET = "met"
    NOT_APPLICABLE = "not_applicable"
    CONFLICTING = "conflicting"
    REQUIRES_DECISION = "requires_decision"  # the change deliberately supersedes the rule
    NOT_CHECKED = "not_checked"


@dataclass(frozen=True)
class CheckerId:
    name: str
    version: str
    deterministic: bool
    uses_model: bool
    uses_network: bool


@dataclass(frozen=True)
class Verdict:
    rule_id: str
    outcome: Outcome
    checker: CheckerId
    evidence: str = ""  # a verbatim span, a file:line or a verdict-ledger reference
    reason: str = ""
    answerer: str = ""  # for not_checked: who must answer (bh, rev, plan, operator)

    @property
    def advisory(self) -> bool:
        """A non-deterministic verdict may be shown to a reviewer; it never answers an item."""
        return not self.checker.deterministic


@dataclass(frozen=True)
class Report:
    change_digest: str
    ruleset_digest: str
    checker: CheckerId
    verdicts: tuple[Verdict, ...]
    notes: tuple[str, ...] = ()

    def status(self) -> Outcome:
        outcomes = {v.outcome for v in self.verdicts}
        for o in (Outcome.CONFLICTING, Outcome.REQUIRES_DECISION, Outcome.NOT_CHECKED):
            if o in outcomes:
                return o
        return Outcome.MET if Outcome.MET in outcomes else Outcome.NOT_APPLICABLE


@dataclass(frozen=True)
class Budget:
    seconds: float = 150.0
    max_rules: int = 60
    max_input_bytes: int = 2_000_000


# --- the port: operations ------------------------------------------------------------------------


class ConventionChecker(Protocol):
    def describe(self) -> CheckerId: ...

    def select(self, rules: RuleSet, change: Change) -> tuple[Rule, ...]:
        """The rules that apply to the change. Pure and deterministic for every checker."""
        ...

    def brief(self, rules: RuleSet, path: str) -> tuple[Rule, ...]:
        """The rules that govern one path (layer 3 reminders). Pure and deterministic."""
        ...

    def check(self, rules: RuleSet, change: Change, budget: Budget) -> Report: ...


# --- the built-in default ------------------------------------------------------------------------

ENFORCEMENT_OF = {
    "repo-policy": Enforcement.DETERMINISTIC,
    "attest": Enforcement.ATTEST,
    "reminder": Enforcement.REMINDER,
}


def load_ruleset(adrs: Iterable[Path] | None = None) -> RuleSet:
    rules = []
    h = hashlib.sha256()
    for adr in sorted(adrs if adrs is not None else MAPPER.policy_adrs()):
        h.update(adr.name.encode() + b"\0" + adr.read_bytes())
        for p in RP.parse_policies(adr):
            if MAPPER.is_withdrawn(p):
                continue
            paths, statuses = p.scope()
            kind, _, _ = p.enforcement()
            level = Level.SHOULD if p.level == "SHOULD" else Level.MUST
            rules.append(
                Rule(
                    id=p.id,
                    level=level,
                    statement=p.fields.get("statement", ""),
                    paths=tuple(paths),
                    statuses=frozenset(statuses),
                    enforcement=ENFORCEMENT_OF.get(kind, Enforcement.REMINDER),
                    source=adr.name,
                )
            )
    return RuleSet(tuple(rules), "sha256:" + h.hexdigest())


def no_paths_plan_report(rules: RuleSet, change: Change, checker: CheckerId) -> Report | None:
    """The one place the no-paths rule lives, shared by every checker (built-in and adapter).

    A plan that declares no paths excludes nothing: every rule may apply and none is judged, so
    every rule is `not_checked` with answerer `plan`, never `not_applicable`. Returns None for any
    other change."""
    if change.kind is not ChangeKind.PLAN or change.paths:
        return None
    return Report(
        change.digest(),
        rules.digest,
        checker,
        tuple(
            Verdict(
                r.id, Outcome.NOT_CHECKED, checker, reason="plan declares no paths", answerer="plan"
            )
            for r in rules.rules
        ),
        ("plan declares no paths; no rule can be excluded",),
    )


@dataclass
class RegistryChecker:
    """Built-in default: the registry, no model. `ledger` maps (head tree, rule id) to a verdict
    and its reference (the attest ledger or the probe's recorded selection). Keyed by tree, so a
    verdict recorded at another tree, or for a plan (no head tree), never answers this change."""

    ledger: dict[tuple[str, str], tuple[bool, str]] = field(default_factory=dict)

    def describe(self) -> CheckerId:
        return CheckerId(
            "bh-registry", "0-spike", deterministic=True, uses_model=False, uses_network=False
        )

    def select(self, rules: RuleSet, change: Change) -> tuple[Rule, ...]:
        out = []
        for rule in rules.rules:
            if any(
                p.status in rule.statuses and RP.matches(p.path, rule.paths, "git")
                for p in change.paths
            ):
                out.append(rule)
        return tuple(out)

    def brief(self, rules: RuleSet, path: str) -> tuple[Rule, ...]:
        return tuple(r for r in rules.rules if RP.matches(path, r.paths, "git"))

    def check(self, rules: RuleSet, change: Change, budget: Budget) -> Report:
        me = self.describe()
        unscoped = no_paths_plan_report(rules, change, me)
        if unscoped is not None:
            return unscoped
        verdicts = []
        for rule in self.select(rules, change):
            if rule.enforcement is Enforcement.DETERMINISTIC:
                key = (change.head_tree or "", rule.id)
                if change.head_tree and key in self.ledger:
                    green, ref = self.ledger[key]
                    verdicts.append(
                        Verdict(rule.id, Outcome.MET if green else Outcome.CONFLICTING, me, ref)
                    )
                else:
                    verdicts.append(
                        Verdict(
                            rule.id,
                            Outcome.NOT_CHECKED,
                            me,
                            reason="no verdict at this tree",
                            answerer="bh",
                        )
                    )
            elif rule.enforcement is Enforcement.ATTEST:
                verdicts.append(
                    Verdict(
                        rule.id,
                        Outcome.NOT_CHECKED,
                        me,
                        reason="review-attestation item",
                        answerer="plan" if change.kind is ChangeKind.PLAN else "rev",
                    )
                )
            else:
                verdicts.append(
                    Verdict(
                        rule.id,
                        Outcome.NOT_CHECKED,
                        me,
                        reason="reminder: brief and claim",
                        answerer="",
                    )
                )
        return Report(change.digest(), rules.digest, me, tuple(verdicts))


# --- the optional adapter, sketched --------------------------------------------------------------

ACTUAL_OUTCOME = {
    "followed": Outcome.MET,
    "not_applicable": Outcome.NOT_APPLICABLE,
    "conflicting": Outcome.CONFLICTING,
    "requires_decision": Outcome.REQUIRES_DECISION,
}
# Exit codes of `actual impl-check` 0.25.0 (its --help): 0 checked, no conflict; 1 a conflict;
# 6 could not run; 5 report not written; 78 refused by the vendor's version gate. A run that
# checked carries the status its exit code names; any other exit did not check.
ACTUAL_EXIT_STATUS = {0: "conforming", 1: "conflicting"}
# Worst first when one rule is judged twice: an unparsed or unknown verdict is not_checked.
SEVERITY = {
    Outcome.NOT_APPLICABLE: 0,
    Outcome.MET: 1,
    Outcome.NOT_CHECKED: 2,
    Outcome.REQUIRES_DECISION: 3,
    Outcome.CONFLICTING: 4,
}
NOTE_CHARS = 200  # vendor text kept in a note, an evidence span or a reason is cut to this length
LISTED_IDS = 10  # a note that lists dropped rule ids names at most this many
# The top-level keys `actual impl-check --json` 0.25.0 was seen to print (eval_actual.py reads
# them). Any other key (`partial`, `truncated`, `skipped_files`, ...) could qualify the result, so
# a run that carries one is not a clean checked result.
ACTUAL_KEYS = frozenset(
    {"status", "verdicts", "reason", "detail", "runner", "documents_selected", "rules", "selection"}
)


class _NotChecked(Exception):
    """The run, as a whole, judged nothing the port can use; the message is the note."""


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("a JSON object repeats a key")
    return dict(pairs)


JSON_KIND = {
    type(None): "missing or null",
    bool: "a boolean",
    int: "a number",
    float: "a number",
    list: "a list",
    dict: "an object",
}


def _text(value: object) -> str:
    """Vendor text kept in a report: a string cut to NOTE_CHARS, with any lone surrogate replaced
    so that the report always encodes as UTF-8; anything else is dropped (its kind is not text)."""
    if not isinstance(value, str):
        return ""
    return value[:NOTE_CHARS].encode("utf-8", "replace").decode("utf-8")


def _listed(ids: Iterable[str]) -> str:
    """Vendor ids for a note: sorted, each shown quoted and cut, at most LISTED_IDS of them."""
    ordered = sorted(ids)
    head = ", ".join(_shown(i) for i in ordered[:LISTED_IDS])
    more = len(ordered) - LISTED_IDS
    return head + (f" and {more} more" if more > 0 else "")


def _shown(value: object) -> str:
    """A vendor value for a note: a string quoted and cut, anything else by its kind only (never
    its repr, which could be huge or deeply nested)."""
    if isinstance(value, str):
        return repr(value[:60])
    return JSON_KIND.get(type(value), f"a {type(value).__name__}")


@dataclass
class ActualCliAdapter:
    """Sketch of the optional `bh plugin` adapter. Never part of a gate (non-deterministic)."""

    version: str = "0.25.0"
    rules_dir: str = "<generated, scratch>"  # rendered from the registry, never committed

    def describe(self) -> CheckerId:
        return CheckerId(
            "actual-cli", self.version, deterministic=False, uses_model=True, uses_network=True
        )

    def argv(self, change: Change, diff_file: str) -> list[str]:
        if change.kind is ChangeKind.PLAN:
            return [
                "actual",
                "plan-check",
                "--plan-file",
                diff_file,
                "--rules-dir",
                self.rules_dir,
                "--json",
            ]
        return [
            "actual",
            "impl-check",
            "--diff-file",
            diff_file,
            "--rules-dir",
            self.rules_dir,
            "--no-rank",
            "--json",
        ]

    def select(self, rules: RuleSet, change: Change) -> tuple[Rule, ...]:
        # The vendor's own selection is `impl-check --selection-only --no-rank`; the port's select
        # stays the registry's so that briefs and attestation items do not depend on the vendor.
        return RegistryChecker().select(rules, change)

    def brief(self, rules: RuleSet, path: str) -> tuple[Rule, ...]:
        return RegistryChecker().brief(rules, path)

    def from_output(
        self,
        rules: RuleSet,
        change: Change,
        exit_code: int,
        stdout: str,
        budget: Budget | None = None,
    ) -> Report:
        """Map one vendor run back to the port, conservatively: nothing unjudged or unparsed is green.

        * A plan that declares no paths is `not_checked` on every rule (`no_paths_plan_report`),
          whatever the vendor printed. An empty selection is `not_applicable`, as the built-in
          says, and the vendor output is not consulted.
        * The report covers exactly the built-in's selection: verdicts on other rules (outside the
          selection, or not in the registry) are dropped, and each drop is noted.
        * Every selected rule is `not_checked` (the run judged nothing usable) when: the exit is
          not 0 or 1; the output is larger than `budget.max_input_bytes` (UTF-8); the output is
          not exactly one JSON object (empty, not JSON, a non-object, a repeated key, nested too
          deep, or any text before or after it, such as the vendor's note that files were left
          out); the object has a top-level key outside `ACTUAL_KEYS`; the status is not
          `conforming` or `conflicting`; the status is not the one the exit code names, or the
          run claims a conflict it does not show, or shows one it does not claim; exit 1 shows
          conflicts only on rules outside the selection (unknown or misspelled ids included);
          `verdicts` is not a list; or an entry names no rule (it could judge any selected rule).
        * A selected rule the vendor did not judge is `not_checked`. A verdict that is not one of
          the four known strings is `not_checked`, and noted. A rule judged twice keeps its most
          severe outcome, and is noted.
        * Vendor text is bounded: evidence and reason are cut to NOTE_CHARS (lone surrogates
          replaced), a repeated note is kept once with its count, and a list of dropped ids names
          at most LISTED_IDS of them.
        * Any other failure while mapping is `not_checked` on every selected rule, never a crash.
        """
        me = self.describe()
        unscoped = no_paths_plan_report(rules, change, me)
        if unscoped is not None:
            return unscoped
        selected = self.select(rules, change)
        if not selected:
            return Report(
                change.digest(),
                rules.digest,
                me,
                (),
                ("no rule selected by the registry; the vendor output is not consulted",),
            )
        try:
            verdicts, notes = self._map(selected, exit_code, stdout, budget or Budget())
        except _NotChecked as e:
            verdicts, notes = (), (str(e),)
        except Exception as e:  # noqa: BLE001  (a mapping bug must not be green or crash a pre-pass)
            verdicts, notes = (), (f"actual output not mapped: {type(e).__name__}",)
        if not verdicts:
            reason = notes[0]
            verdicts = tuple(
                Verdict(r.id, Outcome.NOT_CHECKED, me, reason=reason) for r in selected
            )
        return Report(change.digest(), rules.digest, me, tuple(verdicts), tuple(notes))

    def _map(
        self, selected: tuple[Rule, ...], exit_code: int, stdout: str, budget: Budget
    ) -> tuple[tuple[Verdict, ...], tuple[str, ...]]:
        me = self.describe()
        if not isinstance(exit_code, int) or isinstance(exit_code, bool):
            raise _NotChecked(f"actual exit code is {_shown(exit_code)}, not an integer")
        if not isinstance(stdout, str):
            raise _NotChecked(f"actual exit {exit_code}: output is {_shown(stdout)}, not text")
        if (
            len(stdout) > budget.max_input_bytes
            or len(stdout.encode("utf-8", "surrogatepass")) > budget.max_input_bytes
        ):
            raise _NotChecked(
                f"actual exit {exit_code}: output larger than {budget.max_input_bytes} bytes, "
                "not read"
            )
        text = stdout.strip()
        try:
            data, end = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys).raw_decode(text)
        except (ValueError, RecursionError) as e:
            raise _NotChecked(
                f"actual exit {exit_code}: output not parsed as JSON ({type(e).__name__})"
            ) from None
        rest = text[end:].strip()
        if rest:
            raise _NotChecked(
                f"actual exit {exit_code}: text after the JSON document, the check may be "
                f"partial: {rest[:NOTE_CHARS]!r}"
            )
        if not isinstance(data, dict):
            raise _NotChecked(
                f"actual exit {exit_code}: output is {_shown(data)}, not a JSON object"
            )
        status = data.get("status")
        if exit_code not in ACTUAL_EXIT_STATUS:
            reason = data.get("reason")
            raise _NotChecked(
                f"actual exit {exit_code}: did not check"
                + (f" ({_text(reason)})" if isinstance(reason, str) else "")
            )
        if not isinstance(status, str) or status not in ACTUAL_EXIT_STATUS.values():
            raise _NotChecked(
                f"actual exit {exit_code}: status {_shown(status)} is not a checked run"
            )
        extra = sorted(k for k in data if k not in ACTUAL_KEYS)
        if extra:
            raise _NotChecked(
                f"actual exit {exit_code}: unknown top-level keys, the result may be qualified: "
                + _listed(extra)
            )
        entries = data.get("verdicts")
        if not isinstance(entries, list):
            raise _NotChecked(f"actual exit {exit_code}: verdicts is {_shown(entries)}, not a list")
        wanted = {r.id for r in selected}
        judged: dict[str, Verdict] = {}
        dropped: set[str] = set()
        notes: dict[str, int] = {}  # note -> times seen, in first-seen order
        conflict_in = conflict_out = False
        for i, v in enumerate(entries):
            rid = v.get("rule_id") if isinstance(v, dict) else None
            if not isinstance(rid, str) or not rid:
                raise _NotChecked(
                    f"actual exit {exit_code}: verdict entry {i} names no rule, so it could judge "
                    "any selected rule"
                )
            raw = v.get("verdict")
            outcome = ACTUAL_OUTCOME.get(raw) if isinstance(raw, str) else None
            if rid not in wanted:
                conflict_out = conflict_out or outcome is Outcome.CONFLICTING
                dropped.add(rid)
                continue
            conflict_in = conflict_in or outcome is Outcome.CONFLICTING
            if outcome is None:
                note = f"{rid}: unknown verdict {_shown(raw)}, not_checked"
                notes[note] = notes.get(note, 0) + 1
                outcome = Outcome.NOT_CHECKED
            verdict = Verdict(rid, outcome, me, _text(v.get("span")), _text(v.get("reason")))
            prior = judged.get(rid)
            if prior is not None:
                note = f"{rid}: judged more than once, the most severe kept"
                notes[note] = notes.get(note, 0) + 1
            if prior is None or SEVERITY[verdict.outcome] > SEVERITY[prior.outcome]:
                judged[rid] = verdict
        claimed = ACTUAL_EXIT_STATUS[exit_code]
        conflict_shown = conflict_in or conflict_out
        if status != claimed or conflict_shown != (claimed == "conflicting"):
            raise _NotChecked(
                f"actual exit {exit_code}: incoherent run (status {status!r}, "
                f"{'a' if conflict_shown else 'no'} conflicting verdict in the output)"
            )
        if claimed == "conflicting" and not conflict_in:
            raise _NotChecked(
                f"actual exit {exit_code}: every conflict shown is outside the selection, so the "
                "exit says nothing about a selected rule; dropped verdicts: " + _listed(dropped)
            )
        verdicts = tuple(
            judged.get(r.id)
            or Verdict(r.id, Outcome.NOT_CHECKED, me, reason="selected, not judged by the adapter")
            for r in selected
        )
        out = [n if c == 1 else f"{n} ({c} times)" for n, c in notes.items()]
        if dropped:
            out.insert(0, "dropped verdicts outside the selection: " + _listed(dropped))
        unjudged = [r.id for r in selected if r.id not in judged]
        if unjudged:
            out.append(f"{len(unjudged)} of {len(selected)} selected rules not judged")
        return verdicts, tuple(out)


# --- attestation-record pre-pass (layer 2) -------------------------------------------------------


def prepass_annotations(report: Report) -> dict[str, dict]:
    """What a submit pre-pass adds to `review.attestation`: advisory notes per item, never answers.

    The record format is bh-qiehr2's (E5); this adds a sibling `prepass` map keyed by item id, so
    A5 (missing or unknown item) and A11 (answerer kind) are unchanged.
    """
    out = {}
    for v in report.verdicts:
        if v.outcome in (Outcome.CONFLICTING, Outcome.REQUIRES_DECISION) or (
            v.outcome is Outcome.MET and v.advisory
        ):
            out[v.rule_id] = {
                "checker": f"{report.checker.name}@{report.checker.version}",
                "outcome": str(v.outcome),
                "evidence": v.evidence,
                "advisory": v.advisory,
            }
    return out


# --- command line --------------------------------------------------------------------------------


def plan(base: str, head: str) -> int:
    rules = load_ruleset()
    changes = RP.diff(base, head)
    change = Change(
        ChangeKind.DIFF,
        "<bead>",
        base,
        head,
        tuple(ChangedPath(c.path, c.status) for c in changes),
    )
    report = RegistryChecker().check(rules, change, Budget())
    print(f"# ruleset {rules.digest[:19]}; {len(rules.rules)} rules; change {change.digest()[:19]}")
    for v in report.verdicts:
        print(f"{v.rule_id}\t{v.outcome}\t{v.answerer or '-'}\t{v.reason}")
    return 0


def selftest() -> int:
    failures: list[str] = []

    def check(name: str, ok: bool) -> None:
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failures.append(name)

    rules = load_ruleset()
    check("43 rules from the 5 policy ADRs", len(rules.rules) == 43)
    counts = {e: sum(1 for r in rules.rules if r.enforcement is e) for e in Enforcement}
    check(
        "15 deterministic, 18 attest, 10 reminders",
        (
            counts[Enforcement.DETERMINISTIC],
            counts[Enforcement.ATTEST],
            counts[Enforcement.REMINDER],
        )
        == (15, 18, 10),
    )
    floor = Change(
        ChangeKind.DIFF,
        "bh-k4g7z0",
        "base",
        "head",
        (
            ChangedPath("src/beadhive/modules/config/contracts.py", "M"),
            ChangedPath("docs/CONFIGURATION.md", "M"),
        ),
    )
    reg = RegistryChecker(ledger={("head", "CFG-1"): (False, "attest:repo-policy@head")})
    report = reg.check(rules, floor, Budget())
    by = {v.rule_id: v for v in report.verdicts}
    check(
        "a config change (contracts.py, CONFIGURATION.md) selects CFG-1 and CFG-7",
        {"CFG-1", "CFG-7"} <= set(by),
    )
    check("CFG-1 answered from the ledger, red", by["CFG-1"].outcome is Outcome.CONFLICTING)
    check(
        "CFG-7 left to the reviewer",
        by["CFG-7"].outcome is Outcome.NOT_CHECKED and by["CFG-7"].answerer == "rev",
    )
    check("registry verdicts are not advisory", not by["CFG-1"].advisory)
    check("report status is conflicting", report.status() is Outcome.CONFLICTING)
    test_change = Change(
        ChangeKind.DIFF, "b", "x", "y", (ChangedPath("tests/test_release_lane.py", "A"),)
    )
    sel = {r.id for r in reg.select(rules, test_change)}
    check("a new top-level test selects INV-1 (git-glob tests/**/*.py)", "INV-1" in sel)
    deleted = Change(
        ChangeKind.DIFF, "b", "x", "y", (ChangedPath("tests/test_release_lane.py", "D"),)
    )
    check(
        "a deletion selects INT-6, an add does not",
        "INT-6" in {r.id for r in reg.select(rules, deleted)} and "INT-6" not in sel,
    )
    check(
        "brief ignores change type",
        "INT-6" in {r.id for r in reg.brief(rules, "tests/test_release_lane.py")},
    )
    check("change digest is stable", floor.digest() == Change(**{**floor.__dict__}).digest())
    other_tree = Change(**{**floor.__dict__, "head_tree": "other"})
    by_other = {v.rule_id: v for v in reg.check(rules, other_tree, Budget()).verdicts}
    check(
        "a ledger verdict at another tree does not answer this one",
        by_other["CFG-1"].outcome is Outcome.NOT_CHECKED and by_other["CFG-1"].answerer == "bh",
    )
    a = Change(ChangeKind.DIFF, "b", "x\0y", "z", ())
    b = Change(ChangeKind.DIFF, "b", "x", "y\0z", ())
    check(
        "digest is length-prefixed: a NUL inside a field does not collide", a.digest() != b.digest()
    )
    check(
        "digest tells an absent head tree from an empty one",
        Change(ChangeKind.PLAN, "b", "x", None, ()).digest()
        != Change(ChangeKind.PLAN, "b", "x", "", ()).digest(),
    )
    empty_plan = reg.check(rules, Change(ChangeKind.PLAN, "b", "x", None, ()), Budget())
    check(
        "a plan with no declared paths is not_checked for every rule, never not_applicable",
        empty_plan.status() is Outcome.NOT_CHECKED
        and len(empty_plan.verdicts) == len(rules.rules)
        and all(v.answerer == "plan" for v in empty_plan.verdicts),
    )
    adapter = ActualCliAdapter()
    sample = json.dumps(
        {
            "status": "conflicting",
            "runner": "claude-cli (planted)",
            "documents_selected": 2,
            "verdicts": [
                {
                    "doc_slug": "bh-cfg-7-x",
                    "rule_id": "CFG-7",
                    "verdict": "conflicting",
                    "span": "diff --git a/x b/x",
                    "reason": "r",
                },
                {
                    "doc_slug": "bh-cfg-6-x",
                    "rule_id": "CFG-6",
                    "verdict": "followed",
                    "span": "s",
                    "reason": "r",
                },
                {"doc_slug": "vendor-own", "rule_id": "R-X-001", "verdict": "conflicting"},
            ],
        }
    )
    rep = adapter.from_output(rules, floor, 1, sample)
    ids = {v.rule_id: v for v in rep.verdicts}
    check(
        "adapter maps conflicting and followed",
        ids["CFG-7"].outcome is Outcome.CONFLICTING and ids["CFG-6"].outcome is Outcome.MET,
    )
    check("adapter drops rules the registry does not define", "R-X-001" not in ids)
    check("adapter verdicts are advisory", all(v.advisory for v in rep.verdicts))
    notrun = adapter.from_output(rules, floor, 6, '{"status":"not_checked","reason":"no_runner"}')
    check(
        "exit 6 becomes not_checked for every selected rule",
        notrun.verdicts and all(v.outcome is Outcome.NOT_CHECKED for v in notrun.verdicts),
    )
    selected = {r.id for r in adapter.select(rules, floor)}
    check(
        "adapter report covers exactly the built-in selection",
        {v.rule_id for v in rep.verdicts} == selected and len(selected) > 2,
    )
    check(
        "selected rules the adapter did not judge are not_checked, and noted",
        all(
            v.outcome is Outcome.NOT_CHECKED
            for v in rep.verdicts
            if v.rule_id not in {"CFG-6", "CFG-7"}
        )
        and any("not judged" in n for n in rep.notes),
    )
    outside = next(r.id for r in rules.rules if r.id not in selected)
    stray = adapter.from_output(
        rules,
        floor,
        1,
        json.dumps(
            {"status": "conflicting", "verdicts": [{"rule_id": outside, "verdict": "conflicting"}]}
        ),
    )
    check(
        "a registry rule outside the selection is dropped, and noted",
        outside not in {v.rule_id for v in stray.verdicts}
        and any(outside in n for n in stray.notes)
        and stray.status() is Outcome.NOT_CHECKED,
    )
    one_of_many = adapter.from_output(
        rules,
        floor,
        0,
        json.dumps(
            {"status": "conforming", "verdicts": [{"rule_id": "CFG-6", "verdict": "followed"}]}
        ),
    )
    check(
        "judging 1 of the selected rules is not met overall",
        one_of_many.status() is Outcome.NOT_CHECKED
        and sum(v.outcome is Outcome.NOT_CHECKED for v in one_of_many.verdicts)
        == len(selected) - 1,
    )
    for label, code, out in (
        ("exit 1 with unparseable output", 1, "This change is too large to check in full."),
        ("exit 0 with empty output", 0, ""),
        ("exit 1 with no verdicts", 1, '{"status":"conflicting","verdicts":[]}'),
        ("exit 0 with a non-object JSON", 0, "[]"),
    ):
        r = adapter.from_output(rules, floor, code, out)
        check(
            f"{label} is not_checked for every selected rule, never green",
            r.status() is Outcome.NOT_CHECKED
            and {v.rule_id for v in r.verdicts} == selected
            and all(v.outcome is Outcome.NOT_CHECKED for v in r.verdicts),
        )
    twice = adapter.from_output(
        rules,
        floor,
        1,
        json.dumps(
            {
                "status": "conflicting",
                "verdicts": [
                    {"rule_id": "CFG-7", "verdict": "conflicting"},
                    {"rule_id": "CFG-7", "verdict": "followed"},
                ],
            }
        ),
    )
    check(
        "a rule judged twice keeps its most severe outcome",
        {v.rule_id: v for v in twice.verdicts}["CFG-7"].outcome is Outcome.CONFLICTING,
    )
    gate = adapter.from_output(rules, floor, 78, "")
    check(
        "version-gate refusal (78) is not_checked, never green",
        gate.status() is Outcome.NOT_CHECKED,
    )
    sel_ids = [r.id for r in adapter.select(rules, floor)]

    def run(status: object, verdicts: object, **extra: object) -> str:
        return json.dumps({"status": status, "verdicts": verdicts, **extra})

    def each(verdict: object, ids: Sequence[str] = sel_ids) -> list[dict]:
        return [{"rule_id": r, "verdict": verdict} for r in ids]

    def green(r: Report) -> bool:
        return r.status() in (Outcome.MET, Outcome.NOT_APPLICABLE)

    def all_unchecked(r: Report, ids: Iterable[str] = sel_ids) -> bool:
        return (
            r.status() is Outcome.NOT_CHECKED
            and [v.rule_id for v in r.verdicts] == list(ids)
            and all(v.outcome is Outcome.NOT_CHECKED for v in r.verdicts)
        )

    clean = adapter.from_output(rules, floor, 0, run("conforming", each("followed")))
    check(
        "a clean exit 0 run judging every selected rule followed is met (the adapter can be green)",
        clean.status() is Outcome.MET and clean.notes == (),
    )
    no_paths = Change(ChangeKind.PLAN, "b", "x", None, ())
    for label, code, out in (("exit 6, empty output", 6, ""), ("exit 0, {}", 0, "{}")):
        r = adapter.from_output(rules, no_paths, code, out)
        check(
            f"adapter, plan with no declared paths, {label}: not_checked on every rule, answerer plan",
            all_unchecked(r, [x.id for x in rules.rules])
            and all(v.answerer == "plan" for v in r.verdicts),
        )
    left_out = "These files were left out of the check: src/beadhive/cli.py"
    partial = adapter.from_output(
        rules, floor, 0, run("conforming", each("followed")) + "\n" + left_out
    )
    check(
        "the vendor's left-out note after the JSON makes every selected rule not_checked, note kept",
        all_unchecked(partial) and any(left_out in n for n in partial.notes),
    )
    for label, code, status in (
        ("exit 1, status conflicting", 1, "conflicting"),
        ("exit 1, status conforming", 1, "conforming"),
        ("exit 0, status conflicting", 0, "conflicting"),
    ):
        r = adapter.from_output(rules, floor, code, run(status, each("followed")))
        check(
            f"{label}, every selected rule followed, no conflict anywhere: incoherent, not_checked",
            all_unchecked(r) and any("incoherent" in n for n in r.notes),
        )
    for status in ("error", "not_checked", None, ["conforming"]):
        r = adapter.from_output(rules, floor, 0, run(status, each("followed")))
        check(f"status {_shown(status)} with every rule followed is not_checked", all_unchecked(r))
    for label, value in (("a list", []), ("an object", {"v": "followed"}), ("null", None)):
        verdicts = each("followed")
        verdicts[0]["verdict"] = value
        r = adapter.from_output(rules, floor, 0, run("conforming", verdicts))
        v0 = {v.rule_id: v for v in r.verdicts}[sel_ids[0]]
        check(
            f"a verdict that is {label} is not_checked and noted, no crash",
            v0.outcome is Outcome.NOT_CHECKED
            and r.status() is Outcome.NOT_CHECKED
            and any(sel_ids[0] in n and "unknown verdict" in n for n in r.notes),
        )
    for label, out in (("array", "[" * 100_000), ("object", '{"a":' * 100_000)):
        check(
            f"JSON nested 100000 deep ({label}) is not_checked, no crash",
            all_unchecked(adapter.from_output(rules, floor, 0, out)),
        )
    upper = adapter.from_output(rules, floor, 0, run("conforming", each("FOLLOWED")))
    check(
        "an unknown verdict string (FOLLOWED) is not_checked, and noted per rule",
        all_unchecked(upper)
        and sum("unknown verdict 'FOLLOWED'" in n for n in upper.notes) == len(sel_ids),
    )
    elsewhere = adapter.from_output(
        rules,
        floor,
        1,
        run("conflicting", each("followed") + [{"rule_id": outside, "verdict": "conflicting"}]),
    )
    check(
        "exit 1 whose only conflict is outside the selection: not_checked on every selected rule, "
        "the drop noted",
        all_unchecked(elsewhere)
        and any(outside in n and "outside the selection" in n for n in elsewhere.notes),
    )
    for label, rid in (
        ("an unknown id", "ZZZ-404"),
        ("a lowercase id", sel_ids[0].lower()),
        ("an id with a trailing space", sel_ids[0] + " "),
        ("an id with a zero-width space", sel_ids[0] + "\u200b"),
    ):
        r = adapter.from_output(
            rules,
            floor,
            1,
            run("conflicting", each("followed") + [{"rule_id": rid, "verdict": "conflicting"}]),
        )
        check(
            f"exit 1 whose only conflict is on {label}: not_checked on every selected rule, noted",
            all_unchecked(r) and any("outside the selection" in n for n in r.notes),
        )
    both = adapter.from_output(
        rules,
        floor,
        1,
        run(
            "conflicting",
            [{"rule_id": sel_ids[0], "verdict": "conflicting"}]
            + each("followed", sel_ids[1:])
            + [{"rule_id": outside, "verdict": "conflicting"}],
        ),
    )
    check(
        "exit 1 with a conflict inside and one outside the selection: conflicting, the drop noted",
        both.status() is Outcome.CONFLICTING and any(outside in n for n in both.notes),
    )
    good_run = run("conforming", each("followed"))
    small = Budget(max_input_bytes=len(good_run.encode()) - 1)
    check(
        "output one byte over budget.max_input_bytes is not_checked on every selected rule",
        all_unchecked(adapter.from_output(rules, floor, 0, good_run, small))
        and adapter.from_output(
            rules, floor, 0, good_run, Budget(max_input_bytes=len(good_run))
        ).status()
        is Outcome.MET,
    )
    check(
        "output over the default 2,000,000 bytes is not_checked, even when it is clean JSON",
        all_unchecked(
            adapter.from_output(
                rules,
                floor,
                0,
                run(
                    "conforming",
                    [{**e, "span": "A" * 2_000_000} for e in each("followed")],
                ),
            )
        ),
    )
    long_text = adapter.from_output(
        rules,
        floor,
        0,
        run(
            "conforming",
            [{**e, "span": "A" * 50_000, "reason": "B" * 50_000} for e in each("followed")],
        ),
    )
    check(
        "evidence and reason are cut to NOTE_CHARS, and the pre-pass carries the cut evidence",
        long_text.status() is Outcome.MET
        and all(len(v.evidence) == len(v.reason) == NOTE_CHARS for v in long_text.verdicts)
        and all(len(a["evidence"]) == NOTE_CHARS for a in prepass_annotations(long_text).values()),
    )
    dups = adapter.from_output(
        rules,
        floor,
        0,
        run(
            "conforming",
            each("followed") + [{"rule_id": sel_ids[0], "verdict": "followed"}] * 20_000,
        ),
    )
    check(
        "20,000 duplicate entries collapse into one note with its count",
        dups.status() is Outcome.MET
        and dups.notes
        == (f"{sel_ids[0]}: judged more than once, the most severe kept (20000 times)",),
    )
    many = adapter.from_output(
        rules,
        floor,
        0,
        run(
            "conforming",
            each("followed") + [{"rule_id": f"X-{i}", "verdict": "followed"} for i in range(5_000)],
        ),
    )
    check(
        "5,000 dropped ids are listed as 10 and a count",
        many.status() is Outcome.MET
        and len(many.notes) == 1
        and many.notes[0].endswith("and 4990 more")
        and len(many.notes[0]) < 300,
    )
    for key in ("partial", "truncated", "skipped_files"):
        r = adapter.from_output(rules, floor, 0, run("conforming", each("followed"), **{key: True}))
        check(
            f"an unknown top-level key ({key}) is not_checked on every selected rule, noted",
            all_unchecked(r) and any(key in n for n in r.notes),
        )
    lone = adapter.from_output(
        rules,
        floor,
        0,
        run("conforming", [{**e, "reason": "\ud800", "span": "x\udfff"} for e in each("followed")]),
    )
    check(
        "a lone surrogate in a reason or span is replaced, and the report encodes as UTF-8",
        lone.status() is Outcome.MET
        and bool(
            json.dumps(
                [[v.rule_id, v.evidence, v.reason] for v in lone.verdicts] + list(lone.notes),
                ensure_ascii=False,
            ).encode("utf-8")
        ),
    )

    class Broken(ActualCliAdapter):
        def _map(self, *args: object) -> tuple[tuple[Verdict, ...], tuple[str, ...]]:
            raise TypeError("a mapping bug")

    broken = Broken().from_output(rules, floor, 0, run("conforming", each("followed")))
    check(
        "a failure inside the mapping is not_checked on every selected rule, never a crash",
        all_unchecked(broken) and broken.notes == ("actual output not mapped: TypeError",),
    )
    nothing = Change(ChangeKind.DIFF, "b", "x", "y", ())
    check(
        "an empty selection (a diff with no paths) is not_applicable as the built-in says, the vendor not consulted",
        not adapter.select(rules, nothing)
        and adapter.from_output(rules, nothing, 6, "").status() is Outcome.NOT_APPLICABLE
        and reg.check(rules, nothing, Budget()).status() is Outcome.NOT_APPLICABLE,
    )

    # Property-style sweep: exit codes x output shapes x changes. A run is green only when the exit
    # is 0, the output is exactly one JSON object with status conforming, every selected rule has a
    # known green verdict, and the change declares paths. Every other combination is not green,
    # nothing raises, and the report covers exactly the selection (every rule for a no-path plan).
    def shapes(ids: list[str]) -> dict[str, tuple[str, bool]]:
        good = run("conforming", each("followed", ids))
        bad_entry = each("followed", ids)
        mixed = [
            {"rule_id": r, "verdict": "followed" if i % 2 else "not_applicable"}
            for i, r in enumerate(ids)
        ]
        conflict = [{"rule_id": ids[0], "verdict": "conflicting"}] + each("followed", ids[1:])
        other = next(r.id for r in rules.rules if r.id not in ids)

        def conflict_on(rid: str) -> str:
            return run("conflicting", bad_entry + [{"rule_id": rid, "verdict": "conflicting"}])

        return {
            "all followed": (good, True),
            "all not_applicable": (run("conforming", each("not_applicable", ids)), True),
            "followed and not_applicable": (run("conforming", mixed), True),
            "all followed, a followed drop": (
                run("conforming", bad_entry + [{"rule_id": "ZZZ-9", "verdict": "followed"}]),
                True,
            ),
            "one conflicting (red)": (run("conflicting", conflict), False),
            "empty": ("", False),
            "whitespace": (" \n\t", False),
            "plain text": ("This change is too large to check in full.", False),
            "a list": ("[]", False),
            "null": ("null", False),
            "a number": ("123", False),
            "a string": ('"conforming"', False),
            "{}": ("{}", False),
            "no verdicts key": (json.dumps({"status": "conforming"}), False),
            "verdicts null": (run("conforming", None), False),
            "verdicts an object": (run("conforming", {ids[0]: "followed"}), False),
            "verdicts NaN": ('{"status":"conforming","verdicts":NaN}', False),
            "no status": (json.dumps({"verdicts": each("followed", ids)}), False),
            "status error": (run("error", each("followed", ids)), False),
            "status not_checked": (run("not_checked", each("followed", ids)), False),
            "status a list": (run(["conforming"], each("followed", ids)), False),
            "status conflicting, no conflict": (run("conflicting", each("followed", ids)), False),
            "status repeated": (
                '{"status":"conflicting","status":"conforming","verdicts":'
                + json.dumps(each("followed", ids))
                + "}",
                False,
            ),
            "left-out note after": (good + "\n" + left_out, False),
            "two JSON documents": (good + good, False),
            "log line before": ("warn: slow runner\n" + good, False),
            "byte-order mark before": ("﻿" + good, False),
            "truncated": (good[:-3], False),
            "one judged": (run("conforming", each("followed", ids[:1])), False),
            "all but one judged": (run("conforming", each("followed", ids[1:])), False),
            "a duplicate unknown verdict": (
                run("conforming", bad_entry + [{"rule_id": ids[0], "verdict": "weird"}]),
                False,
            ),
            "a non-object entry": (run("conforming", [1] + bad_entry), False),
            "an entry with no rule_id": (
                run("conforming", [{"verdict": "followed"}] + bad_entry),
                False,
            ),
            "an entry with a number rule_id": (
                run("conforming", [{"rule_id": 1, "verdict": "followed"}] + bad_entry),
                False,
            ),
            "an empty rule_id": (
                run("conforming", [{"rule_id": "", "verdict": "followed"}] + bad_entry),
                False,
            ),
            "a list verdict": (
                run("conforming", [{"rule_id": ids[0], "verdict": []}] + bad_entry[1:]),
                False,
            ),
            "an uppercase verdict": (run("conforming", each("FOLLOWED", ids)), False),
            "a conflict outside, status conforming": (
                run("conforming", bad_entry + [{"rule_id": "ZZZ-9", "verdict": "conflicting"}]),
                False,
            ),
            "deep array": ("[" * 100_000, False),
            "deep object": ('{"a":' * 100_000, False),
            "status conflicting, the conflict outside the selection": (conflict_on(other), False),
            "status conflicting, the conflict on an unknown id": (conflict_on("ZZZ-404"), False),
            "status conflicting, the conflict on a lowercase id": (
                conflict_on(ids[0].lower()),
                False,
            ),
            "status conflicting, the conflict on an id with a trailing space": (
                conflict_on(ids[0] + " "),
                False,
            ),
            "status conflicting, the conflict on an id with a zero-width space": (
                conflict_on(ids[0] + "\u200b"),
                False,
            ),
            "over the input budget": (
                run("conforming", [{**e, "span": "A" * 2_000_000} for e in bad_entry]),
                False,
            ),
            "an unknown top-level key": (run("conforming", bad_entry, skipped_files=["x"]), False),
            "a lone surrogate and a long reason": (
                run("conforming", [{**e, "reason": "\ud800" + "B" * 5_000} for e in bad_entry]),
                True,
            ),
        }

    codes: tuple[object, ...] = (0, 1, 2, 5, 6, 78, -9, 255, True, "0", None)
    changes = {
        "diff": floor,
        "plan with paths": Change(
            ChangeKind.PLAN,
            "b",
            "x",
            None,
            (ChangedPath("src/beadhive/modules/config/contracts.py", "M"),),
        ),
        "plan with no paths": no_paths,
    }
    runs = greens = 0
    wrong: list[str] = []
    for cname, change in changes.items():
        ids = [r.id for r in adapter.select(rules, change)] or sel_ids
        cover = [r.id for r in rules.rules] if not change.paths else ids
        for sname, (out, clean_green) in shapes(ids).items():
            for code in codes:
                runs += 1
                try:
                    r = adapter.from_output(rules, change, code, out)  # type: ignore[arg-type]
                except BaseException as e:  # noqa: BLE001
                    wrong.append(f"{cname} / {sname} / exit {code!r}: raised {type(e).__name__}")
                    continue
                want = clean_green and type(code) is int and code == 0 and bool(change.paths)
                greens += green(r)
                if green(r) != want or [v.rule_id for v in r.verdicts] != cover:
                    wrong.append(f"{cname} / {sname} / exit {code!r}: {r.status()}")
                try:
                    texts = [v.reason for v in r.verdicts] + list(r.notes)
                    "".join(texts + [v.evidence for v in r.verdicts]).encode("utf-8")
                    bounded = all(len(v.evidence) <= NOTE_CHARS for v in r.verdicts) and all(
                        len(t) <= 1_000 for t in texts
                    )
                except UnicodeEncodeError:
                    bounded = False
                if not bounded:
                    wrong.append(f"{cname} / {sname} / exit {code!r}: text not bounded UTF-8")
    for w in wrong[:10]:
        print("     " + w)
    check(
        f"sweep: {len(codes)} exit codes x {len(shapes(sel_ids))} output shapes x {len(changes)} "
        f"changes = {runs} runs, none raises, every report's text bounded and UTF-8, green only "
        f"for a clean conforming exit 0 run on a change with paths ({greens} green)",
        not wrong and greens == 10,
    )
    ann = prepass_annotations(rep)
    check(
        "pre-pass annotates the conflict and the advisory met",
        set(ann) == {"CFG-6", "CFG-7"} and ann["CFG-7"]["advisory"],
    )
    check(
        "pre-pass adds nothing for a deterministic met",
        prepass_annotations(
            Report("c", "r", reg.describe(), (Verdict("CFG-1", Outcome.MET, reg.describe()),))
        )
        == {},
    )
    check(
        "plan argv uses plan-check",
        adapter.argv(Change(ChangeKind.PLAN, "b", "x", None, ()), "p.md")[1] == "plan-check",
    )
    print(f"{len(failures)} failures")
    return 1 if failures else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("base")
    p.add_argument("head")
    sub.add_parser("selftest")
    args = parser.parse_args(argv)
    if args.cmd == "plan":
        return plan(args.base, args.head)
    return selftest()


if __name__ == "__main__":
    raise SystemExit(main())
