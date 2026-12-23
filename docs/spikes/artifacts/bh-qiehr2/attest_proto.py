"""Spike bh-qiehr2 prototype: the review attestation gate, computed and checked outside bh.

Not product code. Standard library plus `ssh-keygen`; reads git, writes only stdout and a
temporary directory (the selftest's planted dummy keys).

    uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py items BASE HEAD
        [--title T] [--label L]...
    uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py cases
    uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py load [--after T] [--before T]
    uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py plan-paths REV PATH
    uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py selftest

What it demonstrates:
  * submit side: the applicable items for a change, computed from the draft judgment registry
    (`judgment.registry.md`) and the policy ADRs' own scope fields against the impact
    resolver's diff (bh-si8qhh's `diff`, exact moves paired by blob id);
  * the record a reviewer fills in, and the rules on which `bh work approve` would refuse it;
  * the operator waiver: an SSH signature over a canonical payload, which an agent without the
    operator key cannot produce (`selftest` signs with planted dummy keys only);
  * the seat-naming rule for cross-seat independence;
  * `cases`: the 2026-12-21 incidents replayed through the item computation;
  * `load`: how many items each bead merged in a window would have carried.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bh-si8qhh"))
import registry_proto as rp  # noqa: E402  (bh-si8qhh: ADR parser, git-glob, diff with moves)

REPO = rp.REPO
SCHEMA = "bh.review-attestation/v1"
WAIVER_HEAD = "bh-review-waiver/v1"
VERDICTS = ("met", "na", "departed", "waived")
# Reasons that say nothing. A real loader would use a minimum length as well; the prototype
# refuses these and anything shorter than MIN_REASON characters.
PLACEHOLDERS = {"n/a", "na", "none", "-", "ok", "lgtm", "not applicable", "yes", "done"}
MIN_REASON = 20
CHANGE_STATUS = {"add": {"A"}, "modify": {"M", "T"}, "delete": {"D"}, "any": set("AMDT")}


# --- the ADR source shim: read a file at a git revision ---------------------------------------


class GitFile:
    """Duck-types the `Path` that `registry_proto.parse_policies` reads."""

    def __init__(self, rev: str, path: str) -> None:
        self.rev, self.path = rev, path

    def read_text(self) -> str:
        return subprocess.run(
            ["git", "show", f"{self.rev}:{self.path}"],
            cwd=REPO,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def __str__(self) -> str:
        return f"{self.path}@{self.rev}"


# --- registry ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    id: str
    level: str
    statement: str
    answer: str  # an [answerers] key
    paths: tuple[str, ...] = ()
    statuses: frozenset[str] = frozenset()
    labels: tuple[str, ...] = ()
    title_prefix: str = ""
    source: str = ""  # "ADR path@rev" or "registry"
    check: str = ""  # machine items: the deterministic check whose verdict answers it
    narrow: str = ""  # optional content detector that must also hold (see Detectors)

    def definition(self) -> dict:
        """What the registry digest covers: everything that decides applicability or answers."""
        return {
            "id": self.id,
            "level": self.level,
            "statement": self.statement,
            "answer": self.answer,
            "paths": list(self.paths),
            "statuses": sorted(self.statuses),
            "labels": list(self.labels),
            "title_prefix": self.title_prefix,
            "check": self.check,
            "narrow": self.narrow,
        }


@dataclass
class Registry:
    items: dict[str, Item]
    answerers: dict[str, tuple[str, ...]]
    namespace: str
    principal: str
    findings: list[str] = field(default_factory=list)

    @property
    def digest(self) -> str:
        """Covers the item definitions, the answerer kinds and the waiver namespace and principal.

        The pinned operator public key is not in the draft registry (the prototype takes it as
        an argument); a real loader pins it in the same table, so the digest covers it too.
        """
        body = json.dumps(
            {
                "items": [self.items[k].definition() for k in sorted(self.items)],
                "answerers": {k: list(v) for k, v in sorted(self.answerers.items())},
                "waiver": {"namespace": self.namespace, "principal": self.principal},
            },
            sort_keys=True,
        ).encode()
        return "sha256:" + hashlib.sha256(body).hexdigest()


def _statuses(changes: Iterable[str]) -> frozenset[str]:
    out: set[str] = set()
    for change in changes:
        out |= CHANGE_STATUS.get(change, set())
    return frozenset(out)


def load(path: Path = HERE / "judgment.registry.md") -> Registry:
    doc = tomllib.loads(rp._toml_block(path))
    policies: dict[str, rp.AdrPolicy] = {}
    for source in doc["source"]:
        for policy in rp.parse_policies(GitFile(source["rev"], source["adr"])):
            policies[policy.id] = policy
    reg = Registry(
        items={},
        answerers={k: tuple(v) for k, v in doc["answerers"].items()},
        namespace=doc["waiver"]["namespace"],
        principal=doc["waiver"]["principal"],
    )
    for raw in doc["item"]:
        if raw["answer"] not in reg.answerers:
            reg.findings.append(f"{raw['id']}: unknown answerer {raw['answer']!r}")
            continue
        if raw["source"] == "adr":
            policy = policies.get(raw["id"])
            if policy is None:
                reg.findings.append(f"{raw['id']}: no ADR entry loaded")
                continue
            kind, _, _ = policy.enforcement()
            if kind != "attest":
                reg.findings.append(f"{raw['id']}: ADR enforcement is {kind!r}, not an item")
                continue
            paths, statuses = policy.scope()
            item = Item(
                id=policy.id,
                level=policy.level,
                statement=policy.fields.get("statement", ""),
                answer=raw["answer"],
                paths=tuple(paths),
                statuses=frozenset(statuses),
                source=str(policy.adr),
                narrow=raw.get("narrow", ""),
            )
        else:
            when = raw.get("when", {})
            item = Item(
                id=raw["id"],
                level=raw["level"],
                statement=raw["statement"],
                answer=raw["answer"],
                paths=tuple(when.get("paths", ())),
                statuses=_statuses(when.get("changes", ())),
                labels=tuple(when.get("labels", ())),
                title_prefix=when.get("title_prefix", ""),
                source="registry",
                narrow=raw.get("narrow", ""),
            )
        if item.narrow and item.narrow not in NARROWS:
            reg.findings.append(f"{item.id}: unknown detector {item.narrow!r}")
        reg.items[item.id] = item
    if doc.get("machine", {}).get("from_deterministic_adr_rules"):
        for policy in policies.values():
            kind, primary, _ = policy.enforcement()
            if kind != "repo-policy":
                continue
            paths, statuses = policy.scope()
            reg.items[f"{policy.id}:verdict"] = Item(
                id=f"{policy.id}:verdict",
                level=policy.level,
                statement=f"bh records the verdict of {policy.id}'s check at this tree.",
                answer="machine",
                paths=tuple(paths),
                statuses=frozenset(statuses),
                source=str(policy.adr),
                check=primary[0] if primary else "",
            )
    return reg


# --- submit side: applicable items --------------------------------------------------------------


@dataclass(frozen=True)
class Bead:
    id: str = ""
    title: str = ""
    labels: tuple[str, ...] = ()


def _scoped(item: Item, change: rp.Change) -> list[str]:
    """The paths of one change that put it in an item's path scope.

    An exact move (`R`) is a delete of the old path and an add of the new one, so a rule
    scoped to deletions still sees the old path of a move (INT-6).
    """
    sides = []
    if change.status == "R":
        sides = [("D", change.old_path), ("A", change.path)]
    else:
        sides = [(change.status, change.path)]
    return [
        path for status, path in sides if status in item.statuses and rp.matches(path, item.paths)
    ]


# Content detectors a registry item may name in `narrow`. Path-level detectors keep only the
# scoped paths they accept; the change-level one keeps all of them, or none.
NARROWS = ("config-schema-delta", "validator-paths", "clock-read-added")
CONFIG_SCHEMA = re.compile(
    r"src/beadhive/schemas/contracts/v[0-9.]+/artifacts/config-v1\.schema\.json"
)
# Module-qualified clock reads and sleeps only: a bare `monotonic()` after `from time import
# monotonic` is not seen. The detector's recall was not measured (no labelled set).
CLOCK_READ = re.compile(
    r"\b(?:time\.(?:time|time_ns|monotonic|monotonic_ns|perf_counter|perf_counter_ns"
    r"|process_time|process_time_ns|sleep)"
    r"|asyncio\.sleep|datetime\.(?:now|utcnow|today)|date\.today)\("
)
VERDICT_WORKFLOW = ".github/workflows/validate-dispatch.yml"
VALIDATOR_DIGEST = "src/beadhive/modules/work/domain/validator_digest.py"


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout


def _show(rev: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "show", f"{rev}:{path}"], cwd=REPO, capture_output=True, text=True
    )
    return result.stdout if result.returncode == 0 else None


def schema_keys(schema: object, at: tuple[str, ...] = ()) -> dict[tuple[str, ...], tuple]:
    """Every property path of a JSON schema (``$defs`` names included), with its enum if any."""
    out: dict[tuple[str, ...], tuple] = {}
    if isinstance(schema, dict):
        if "enum" in schema:
            out[at] = tuple(sorted(map(str, schema["enum"])))
        for name, sub in (schema.get("properties") or {}).items():
            out.setdefault((*at, name), ())
            out.update(schema_keys(sub, (*at, name)))
        for name, sub in (schema.get("$defs") or {}).items():
            out.update(schema_keys(sub, ("$defs", name)))
        for key in ("items", "additionalProperties", "anyOf", "oneOf", "allOf"):
            subs = schema.get(key)
            for i, sub in enumerate(subs if isinstance(subs, list) else [subs]):
                out.update(schema_keys(sub, (*at, f"{key}{i}")))
    return out


class Detectors:
    """The content detectors for one change (base..head). Each is computed on first use."""

    def __init__(self, base: str, head: str, changes: Sequence[rp.Change]) -> None:
        self.base, self.head, self.changes = base, head, changes
        self._cache: dict[str, object] = {}

    def config_schema_delta(self) -> list[str]:
        """Config keys the change adds, and enum values it widens, in the current schema."""
        if "schema" not in self._cache:
            found: list[str] = []
            for change in self.changes:
                if change.status != "M" or not CONFIG_SCHEMA.fullmatch(change.path):
                    continue
                old, new = _show(self.base, change.path), _show(self.head, change.path)
                if old is None or new is None:
                    continue
                before, after = schema_keys(json.loads(old)), schema_keys(json.loads(new))
                found += [f"new {'.'.join(k)}" for k in sorted(set(after) - set(before))]
                found += [
                    f"widened {'.'.join(k)}"
                    for k in sorted(set(after) & set(before))
                    if set(after[k]) > set(before[k])
                ]
            self._cache["schema"] = found
        return self._cache["schema"]  # type: ignore[return-value]

    def validator_paths(self) -> tuple[str, ...]:
        """VALIDATOR_TOOLING_PATHS at the base, plus the verdict workflow (validator_paths())."""
        if "validator" not in self._cache:
            text = _show(self.base, VALIDATOR_DIGEST) or ""
            match = re.search(r"VALIDATOR_TOOLING_PATHS[^=]*=\s*\((.*?)\)", text, re.S)
            entries = re.findall(r'"([^"]+)"', match.group(1)) if match else []
            self._cache["validator"] = (*entries, VERDICT_WORKFLOW)
        return self._cache["validator"]  # type: ignore[return-value]

    def is_validator(self, path: str) -> bool:
        return any(
            path == e or (e.endswith("/") and path.startswith(e)) for e in self.validator_paths()
        )

    def clock_reads(self) -> set[str]:
        """Python files whose added lines read the wall clock or sleep."""
        if "clock" not in self._cache:
            out = _git("diff", "-U0", "--no-renames", self.base, self.head, "--", "*.py")
            paths, current = set(), ""
            for line in out.splitlines():
                if line.startswith("+++ b/"):
                    current = line[6:]
                elif (
                    line.startswith("+") and not line.startswith("+++") and CLOCK_READ.search(line)
                ):
                    paths.add(current)
            self._cache["clock"] = paths
        return self._cache["clock"]  # type: ignore[return-value]

    def keep(self, narrow: str, why: list[str]) -> list[str]:
        if narrow == "config-schema-delta":
            return why if self.config_schema_delta() else []
        if narrow == "validator-paths":
            return [p for p in why if self.is_validator(p)]
        if narrow == "clock-read-added":
            return [p for p in why if p in self.clock_reads()]
        raise ValueError(narrow)


def applicable(
    reg: Registry,
    changes: Sequence[rp.Change],
    bead: Bead,
    detectors: Detectors | None = None,
) -> dict[str, list[str]]:
    """Item id -> why it applies (paths, or `label:` / `title:` markers). Conditions are ORed.

    With `detectors`, an item that names a `narrow` detector keeps only the scoped paths the
    detector accepts (its label and title conditions are unaffected).
    """
    out: dict[str, list[str]] = {}
    for item in reg.items.values():
        paths: list[str] = []
        if item.paths:
            for change in changes:
                paths += _scoped(item, change)
        if detectors is not None and item.narrow and paths:
            paths = detectors.keep(item.narrow, sorted(set(paths)))
        why = list(paths)
        why += [f"label:{label}" for label in item.labels if label in bead.labels]
        if item.title_prefix and bead.title.startswith(item.title_prefix):
            why.append(f"title:{item.title_prefix}")
        if why:
            out[item.id] = sorted(set(why))
    return dict(sorted(out.items()))


# --- seats and independence ----------------------------------------------------------------------


def handle(seat: str) -> str:
    """The proposed rule's handle: the part after the role prefix, case- and space-normalized.

    Today's rule (beadhive_core.review.person_of) is the same split without normalization.
    """
    return (seat.split("/", 1)[1] if "/" in seat else seat).strip().lower()


def independent(answerer: str, authors: Iterable[str]) -> bool:
    """An answer is independent when its handle is no author's handle.

    `authors` is the assignee, the submitter and every commit author of base..tip. Under the
    seat-naming rule a handle names one agent context, so a shared handle is the same context.
    """
    mine = handle(answerer)
    return all(handle(a) != mine for a in authors if a.strip())


def seat_allowed(reg: Registry, item: Item, seat: str) -> bool:
    """The seat has the item's answerer prefix and a non-empty handle (`rev/` alone is not)."""
    allowed = reg.answerers[item.answer]
    if item.answer == "machine":
        return seat in allowed
    return bool(handle(seat)) and any(seat.startswith(prefix) for prefix in allowed)


# --- the waiver ----------------------------------------------------------------------------------


def waiver_payload(bead: str, tree: str, item: str, registry: str, reason: str) -> bytes:
    """The canonical bytes the operator signs: bound to one bead, tree, item, registry, reason."""
    reason = " ".join(reason.split())
    lines = [
        WAIVER_HEAD,
        f"bead={bead}",
        f"tree={tree}",
        f"item={item}",
        f"registry={registry}",
        f"reason={reason}",
    ]
    return ("\n".join(lines) + "\n").encode()


def sign(key: Path, namespace: str, payload: bytes, workdir: Path) -> str:
    """`ssh-keygen -Y sign` (what the operator runs on the host that holds the key)."""
    message = workdir / "payload"
    message.write_bytes(payload)
    subprocess.run(
        ["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", namespace, str(message)],
        check=True,
        capture_output=True,
    )
    signature = (workdir / "payload.sig").read_text()
    (workdir / "payload.sig").unlink()
    return signature


def verify(signer_pub: str, principal: str, namespace: str, payload: bytes, sig: str) -> bool:
    """`ssh-keygen -Y verify` against exactly one allowed signer (the pinned operator key)."""
    with tempfile.TemporaryDirectory() as tmp:
        allowed = Path(tmp) / "allowed_signers"
        allowed.write_text(f'{principal} namespaces="{namespace}" {signer_pub.strip()}\n')
        sigfile = Path(tmp) / "sig"
        sigfile.write_text(sig)
        result = subprocess.run(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(allowed),
                "-I",
                principal,
                "-n",
                namespace,
                "-s",
                str(sigfile),
            ],
            input=payload,
            capture_output=True,
        )
        return result.returncode == 0


# --- approve side: the record and the refusal rules ----------------------------------------------


@dataclass(frozen=True)
class Context:
    """What approve knows without trusting the record: recomputed, never read from it."""

    bead: str
    tree: str  # the submitted tip's tree
    registry: str  # digest of the registry loaded from the integration base
    expected: Mapping[str, list[str]]  # applicable(...) recomputed at approve
    authors: tuple[str, ...]  # assignee, submitter, commit authors base..tip
    operator_pub: str  # the operator key pinned at the integration base


def refusals(reg: Registry, record: Mapping | None, ctx: Context) -> list[tuple[str, str]]:
    """Every reason approve would refuse; empty means the record passes. Codes are stable."""
    if not record:
        return [("A0-NO-RECORD", ctx.bead)] if ctx.expected else []
    out: list[tuple[str, str]] = []
    if record.get("schema") != SCHEMA:
        out.append(("A1-SCHEMA", str(record.get("schema"))))
    if record.get("bead") != ctx.bead:
        out.append(("A2-WRONG-BEAD", str(record.get("bead"))))
    if record.get("tree") != ctx.tree:
        out.append(("A3-STALE-TREE", f"{record.get('tree')} != {ctx.tree}"))
    if record.get("registry") != ctx.registry:
        out.append(("A4-REGISTRY-MOVED", f"{record.get('registry')} != {ctx.registry}"))
    answers = record.get("items") or {}
    if not isinstance(answers, Mapping):
        out.append(("A1-SCHEMA", f"items is a {type(answers).__name__}, not a mapping"))
        return out
    for missing in sorted(set(ctx.expected) - set(answers)):
        out.append(("A5-MISSING-ITEM", missing))
    for extra in sorted(set(answers) - set(ctx.expected)):
        out.append(("A6-UNKNOWN-ITEM", extra))
    for item_id in sorted(set(answers) & set(ctx.expected)):
        item, answer = reg.items[item_id], answers[item_id]
        out += _item_refusals(reg, item, answer, ctx)
    return out


def _item_refusals(reg: Registry, item: Item, answer: object, ctx: Context) -> list:
    out: list[tuple[str, str]] = []
    if not isinstance(answer, Mapping):
        return [("A7-BAD-VERDICT", f"{item.id}: the answer is a {type(answer).__name__}")]
    verdict = answer.get("verdict")
    by = str(answer.get("by") or "")
    if verdict not in VERDICTS:
        return [("A7-BAD-VERDICT", f"{item.id}: {verdict!r}")]
    if item.answer == "machine":
        # Machine items cannot be waived, by design: a missing verdict is fixed by running the
        # check at this tree, and a red one by changing the tree. A `waived` answer refuses here.
        if by != "bh":
            out.append(("A13-MACHINE-ONLY", f"{item.id}: answered by {by!r}, not bh"))
        elif verdict != "met" or not str(answer.get("verdict_ref", "")).endswith(f"@{ctx.tree}"):
            out.append(("A13-MACHINE-ONLY", f"{item.id}: no green verdict at {ctx.tree}"))
        return out
    if verdict == "waived":
        return _waiver_refusals(reg, item, answer, ctx)
    if not seat_allowed(reg, item, by):
        out.append(("A11-WRONG-SEAT", f"{item.id}: {by!r} is not a {item.answer}"))
    elif not independent(by, ctx.authors):
        out.append(("A12-SELF-ANSWER", f"{item.id}: {by!r} shares a handle with an author"))
    if verdict == "met" and not str(answer.get("evidence") or "").strip():
        out.append(("A8-NO-EVIDENCE", item.id))
    if verdict in ("na", "departed"):
        reason = " ".join(str(answer.get("reason") or "").split())
        if reason.lower() in PLACEHOLDERS or len(reason) < MIN_REASON:
            out.append(("A9-NO-REASON", f"{item.id}: {reason!r}"))
    if verdict == "departed" and item.level != "SHOULD":
        out.append(("A10-DEPART-MUST", item.id))
    return out


def _waiver_refusals(reg: Registry, item: Item, answer: Mapping, ctx: Context) -> list:
    waiver = answer.get("waiver") or {}
    reason = str(answer.get("reason") or "")
    normal = " ".join(reason.split())
    if normal.lower() in PLACEHOLDERS or len(normal) < MIN_REASON:
        # Even a signed waiver needs a reason a later reader can act on.
        return [("A14-BAD-WAIVER", f"{item.id}: reason {normal!r} is a placeholder or too short")]
    if not isinstance(waiver, Mapping):
        return [("A14-BAD-WAIVER", f"{item.id}: the waiver is not a mapping")]
    payload = waiver_payload(ctx.bead, ctx.tree, item.id, ctx.registry, reason)
    signature = str(waiver.get("signature") or "")
    if not signature or not ctx.operator_pub:
        return [("A14-BAD-WAIVER", f"{item.id}: no signature or no pinned operator key")]
    if not verify(ctx.operator_pub, reg.principal, reg.namespace, payload, signature):
        return [("A14-BAD-WAIVER", f"{item.id}: signature does not verify for this payload")]
    return []


# --- the 2026-12-21 cases ------------------------------------------------------------------------

# Each case: the change a reviewer approved (the bead's own `chore(merge): bead` bubble, diffed
# against its first parent, which is exactly what the bead brought), and the bead fields the
# items read. Found with `git log --all --grep 'chore(merge): bead <id>'`.
CASES = [
    (
        "missing reader floor",
        "bh-k4g7z0",
        "261009d46",
        "perf(validation): check/submit runs impact-selected stateful tests",
        (),
    ),
    (
        "unmarked repo read",
        "bh-7yqvzp",
        "161b07203",
        "perf(release): hold other remote dispatches from this frame",
        (),
    ),
    (
        "validator release ordering",
        "bh-atzrge",
        "58dffe5f7",
        "perf(ci): restore a main-built git in validate-setup",
        (),
    ),
    (
        "validator file, the leg-seed CLI",
        "bh-envkyx",
        "d6f6f5f9e",
        "feat(validation): rust legs restore the seed only after verifying its signed manifest",
        (),
    ),
    (
        "ADR overstated numbers",
        "bh-vzvy5c",
        "7db45c30a",
        "Decision: generated artifacts: which go, which become build-time",
        (),
    ),
]


def merge_change(merge: str) -> list[rp.Change]:
    return rp.diff(f"{merge}^1", merge)


def print_items(reg: Registry, got: Mapping[str, list[str]]) -> None:
    """Judgment items one per line with up to three reasons; machine items as one id list."""
    for item_id, why in got.items():
        item = reg.items[item_id]
        if item.answer == "machine":
            continue
        shown = ", ".join(why[:3]) + (f" (+{len(why) - 3})" if len(why) > 3 else "")
        print(f"- {item_id} [{item.level}, {item.answer}]: {shown}")
    machine = [k for k in got if reg.items[k].answer == "machine"]
    print(f"- machine: {', '.join(machine) or 'none'}")


def _detectors(base: str, head: str, changes: Sequence[rp.Change], scope_only: bool):
    return None if scope_only else Detectors(base, head, changes)


def cases(reg: Registry, scope_only: bool = False) -> None:
    for name, bead, merge, title, labels in CASES:
        changes = merge_change(merge)
        det = _detectors(f"{merge}^1", merge, changes, scope_only)
        got = applicable(reg, changes, Bead(bead, title, labels), det)
        if det is not None and det.config_schema_delta():
            print(f"# {bead}: config schema delta: {', '.join(det.config_schema_delta())}")
        print(f"## {name}: {bead} (merge {merge}, {len(changes)} paths)")
        print_items(reg, got)
        print()


def plan_paths(reg: Registry, rev: str, path: str, deletes: Sequence[str] = ()) -> None:
    """Items a plan would carry: every tracked path its text names, taken as a modify, except
    the paths the plan declares deleted (`deletes`), taken as a delete.

    ADR scope only: the content detectors are off, because a plan has no diff to run them on.
    """
    text = GitFile(rev, path).read_text()
    tracked = set(
        subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", rev],
            cwd=REPO,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
    )
    named = sorted(
        {
            token.split(":")[0]
            for token in re.findall(r"`([^`\s]+)`", text)
            if token.split(":")[0] in tracked
        }
    )
    changes = [rp.Change(p, "D" if p in deletes else "M") for p in named]
    got = applicable(reg, changes, Bead())
    print(
        f"# {path}@{rev}: {len(named)} tracked paths named in backticks; "
        f"{sum(c.status == 'D' for c in changes)} declared deleted, the rest taken as M; "
        "ADR scope only (no detectors)"
    )
    print_items(reg, got)


# The three generated files the commit-policy ADR stops committing (bh-cdppxv; step B, the
# `git rm`, is held as bh-vtvldu). `load --retired-gone` drops them from every change, to model
# the item load once they leave the tree.
RETIRED = (
    "docs/design/config-module-structural-metrics.json",
    "docs/design/transport-projection-inventory-v1.json",
    "docs/design/module-inventory-v1.json",
)


def _median(values: Sequence[int]) -> float:
    ordered, n = sorted(values), len(values)
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def load_report(
    reg: Registry, after: str, before: str, scope_only: bool = False, retired_gone: bool = False
) -> None:
    out = _git(
        "log",
        "--all",
        f"--since={after}",
        f"--until={before}",
        "--format=%H %s",
        "--grep=^chore(merge): bead ",
    ).splitlines()
    per_item: Counter[str] = Counter()
    counts: list[int] = []  # every judgment item
    review: list[int] = []  # change-review items only (not answered at kickoff)
    machine_counts: list[int] = []
    schema_beads = 0
    mode = "ADR scope only" if scope_only else "ADR scope narrowed by the registry's detectors"
    if retired_gone:
        mode += "; the 3 retired generated files dropped"
    print(f"# bead merges with committer date in [{after}, {before}): {len(out)}; {mode}")
    print("bead | merge | paths | judgment items | machine items")
    for line in out:
        sha, subject = line.split(" ", 1)
        bead = subject.rsplit(" ", 1)[-1]
        changes = merge_change(sha)
        if retired_gone:
            changes = [c for c in changes if c.path not in RETIRED and c.old_path not in RETIRED]
        det = _detectors(f"{sha}^1", sha, changes, scope_only)
        schema_beads += bool(det is not None and det.config_schema_delta())
        got = applicable(reg, changes, Bead(bead), det)
        judgment = [k for k in got if reg.items[k].answer != "machine"]
        machine = [k for k in got if reg.items[k].answer == "machine"]
        per_item.update(judgment)
        counts.append(len(judgment))
        review.append(sum(reg.items[k].answer != "plan-reviewer" for k in judgment))
        machine_counts.append(len(machine))
        print(
            f"{bead} | {sha[:9]} | {len(changes)} | {','.join(judgment) or '-'} | "
            f"{','.join(machine) or '-'}"
        )
    if not counts:
        return
    n = len(counts)
    print(f"\n# beads: {n}; judgment items per bead: median {_median(counts)}, max {max(counts)}")
    print(f"# beads with no judgment item: {counts.count(0)} of {n}")
    print(
        f"# change-review items per bead (plan-reviewer items excluded): median "
        f"{_median(review)}, max {max(review)}; beads with none: {review.count(0)} of {n}"
    )
    print(
        f"# judgment items in total: {sum(counts)}; machine items in total: {sum(machine_counts)}"
    )
    if not scope_only:
        print(f"# beads whose change adds or widens a config key: {schema_beads} of {n}")
    print("# beads carrying each judgment item:")
    for item_id in sorted(reg.items):
        if reg.items[item_id].answer != "machine":
            print(f"#   {item_id} [{reg.items[item_id].answer}]: {per_item[item_id]}")


# --- selftest -------------------------------------------------------------------------------------


def _record(ctx: Context, answers: dict) -> dict:
    return {
        "schema": SCHEMA,
        "bead": ctx.bead,
        "tree": ctx.tree,
        "registry": ctx.registry,
        "items": answers,
    }


def selftest() -> int:
    reg = load()
    results: list[tuple[str, bool]] = []

    def case(name: str, ok: bool) -> None:
        results.append((name, ok))

    case("registry loads with no findings", not reg.findings)
    attest_ids = {"INV-4", "INV-6", "CFG-3", "CFG-6", "CFG-7", "CFG-11", "TRU-3", "TRU-4"}
    attest_ids |= {"TRU-6", "INT-4", "INT-6", "REV-draft-1", "REV-draft-2", "RAT-draft-1"}
    judgment = {k for k, v in reg.items.items() if v.answer != "machine"}
    case("judgment items are the 11 ADR items and the 3 drafts", judgment == attest_ids)
    machine = {k for k, v in reg.items.items() if v.answer == "machine"}
    want_machine = {"INV-1", "INV-2", "INV-3", "INV-5", "CFG-1", "CFG-2", "CFG-4", "CFG-5"}
    want_machine |= {"TRU-1", "TRU-2", "TRU-7", "INT-2", "INT-3", "INT-7"}
    case(
        "machine items are the 14 deterministic rules",
        machine == {f"{m}:verdict" for m in want_machine},
    )

    # Applicability on synthetic changes.
    contracts = [rp.Change("src/beadhive/modules/config/contracts.py", "M")]
    got = applicable(reg, contracts, Bead())
    case(
        "a config contracts edit carries CFG-6, CFG-11, TRU-6, INT-4 and INV-6",
        {"CFG-6", "CFG-11", "TRU-6", "INT-4", "INV-6"} <= set(got),
    )
    case("it does not carry CFG-3 (scope is the floor file)", "CFG-3" not in got)
    moved = [rp.Change("tests/new_place.py", "R", "tests/old_place.py")]
    got = applicable(reg, moved, Bead())
    case("a move carries INT-6 for its old path", got.get("INT-6") == ["tests/old_place.py"])
    deleted = [rp.Change("docs/x.md", "D")]
    case("a delete carries INT-6", "INT-6" in applicable(reg, deleted, Bead()))
    adr = [rp.Change("docs/design/foo-adr.md", "A")]
    got = applicable(reg, adr, Bead())
    case(
        "a new ADR carries REV-draft-1 and REV-draft-2", {"REV-draft-1", "REV-draft-2"} <= set(got)
    )
    case(
        "a decision bead carries REV-draft-1 with no path",
        "REV-draft-1" in applicable(reg, [], Bead("b", "Decision: x")),
    )
    case(
        "a ratchet label carries RAT-draft-1",
        "RAT-draft-1" in applicable(reg, [], Bead("b", "", ("ratchet:repo-policy",))),
    )
    case(
        "a plain test edit carries no judgment item",
        not {
            k
            for k in applicable(reg, [rp.Change("tests/test_x.py", "M")], Bead())
            if reg.items[k].answer != "machine"
        },
    )
    case(
        "a plain test edit carries INV-1's machine item",
        "INV-1:verdict" in applicable(reg, [rp.Change("tests/test_x.py", "M")], Bead()),
    )

    # The clock-read detector (INV-6's narrow).
    reads = [
        "t = time.time()",
        "t = time.time_ns()",
        "t = time.monotonic()",
        "t = time.monotonic_ns()",
        "t = time.perf_counter()",
        "t = time.process_time()",
        "time.sleep(1)",
        "await asyncio.sleep(0)",
        "now = dt.datetime.now(dt.UTC)",
        "now = datetime.utcnow()",
        "d = dt.date.today()",
        "d = datetime.today()",
    ]
    case(
        "the clock detector sees every module-qualified clock read and sleep",
        all(CLOCK_READ.search(line) for line in reads),
    )
    case(
        "it ignores names that only contain a clock word",
        not any(
            CLOCK_READ.search(line)
            for line in ("x = runtime.timeout(3)", "self.update(date_today=1)", "time.strftime(f)")
        ),
    )

    # The registry digest covers more than the item definitions.
    moved_answerers = Registry(
        items=reg.items,
        answerers={**reg.answerers, "reviewer": ("rev/", "dev/")},
        namespace=reg.namespace,
        principal=reg.principal,
    )
    moved_principal = Registry(
        items=reg.items, answerers=reg.answerers, namespace=reg.namespace, principal="agent"
    )
    case(
        "the digest moves when an answerer kind or the waiver principal changes",
        len({reg.digest, moved_answerers.digest, moved_principal.digest}) == 3,
    )

    # Seats.
    case("rev/adr is not independent of dev/adr", not independent("rev/adr", ["dev/adr"]))
    case("handles are case-normalized", not independent("rev/ADR ", ["dev/adr"]))
    case(
        "rev/adr-r is independent of dev/adr (a string rule)", independent("rev/adr-r", ["dev/adr"])
    )
    case("a commit author counts as an author", not independent("rev/x", ["dev/y", "dev/x"]))

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        keys = {}
        for who in ("operator", "agent"):
            key = work / who
            subprocess.run(
                [
                    "ssh-keygen",
                    "-q",
                    "-t",
                    "ed25519",
                    "-N",
                    "",
                    "-C",
                    f"planted-{who}",
                    "-f",
                    str(key),
                ],
                check=True,
                capture_output=True,
            )
            keys[who] = key
        operator_pub = (work / "operator.pub").read_text()
        items = {
            "CFG-6": ["src/beadhive/modules/config/contracts.py"],
            "INV-6": ["src/beadhive/x.py"],
            "INV-1:verdict": ["tests/test_x.py"],
        }
        ctx = Context(
            bead="bh-t1",
            tree="1" * 40,
            registry=reg.digest,
            expected=items,
            authors=("dev/alpha", "dev/alpha"),
            operator_pub=operator_pub,
        )
        good = {
            "CFG-6": {
                "verdict": "met",
                "by": "rev/beta",
                "evidence": "plan section 3 says per-hive only",
            },
            "INV-6": {
                "verdict": "departed",
                "by": "rev/beta",
                "reason": "the poll loop has no clock seam yet; filed bh-t2",
            },
            "INV-1:verdict": {
                "verdict": "met",
                "by": "bh",
                "verdict_ref": f"probe:stateful@{'1' * 40}",
            },
        }
        case("a complete record passes", refusals(reg, _record(ctx, good), ctx) == [])
        case(
            "no record refuses when items apply",
            [c for c, _ in refusals(reg, None, ctx)] == ["A0-NO-RECORD"],
        )

        def codes(answers: dict, **over) -> list[str]:
            record = {**_record(ctx, answers), **over}
            return [c for c, _ in refusals(reg, record, ctx)]

        case("another schema refuses", codes(good, schema="bh.review/v0") == ["A1-SCHEMA"])
        case("items that are not a mapping refuse", codes(good, items=["CFG-6"]) == ["A1-SCHEMA"])
        case(
            "an answer that is not a mapping refuses",
            codes({**good, "CFG-6": "met"}) == ["A7-BAD-VERDICT"],
        )
        case(
            "an empty rev/ handle refuses",
            codes({**good, "CFG-6": {**good["CFG-6"], "by": "rev/"}}) == ["A11-WRONG-SEAT"],
        )
        case("a stale tree refuses", codes(good, tree="2" * 40) == ["A3-STALE-TREE"])
        case("a moved registry refuses", codes(good, registry="sha256:0") == ["A4-REGISTRY-MOVED"])
        case("another bead's record refuses", codes(good, bead="bh-other") == ["A2-WRONG-BEAD"])
        case(
            "a missing item refuses",
            codes({k: v for k, v in good.items() if k != "CFG-6"}) == ["A5-MISSING-ITEM"],
        )
        case(
            "an unknown item refuses",
            codes({**good, "TRU-3": good["CFG-6"]}) == ["A6-UNKNOWN-ITEM"],
        )
        case(
            "met without evidence refuses",
            codes({**good, "CFG-6": {"verdict": "met", "by": "rev/beta"}}) == ["A8-NO-EVIDENCE"],
        )
        case(
            "a placeholder reason refuses",
            codes({**good, "CFG-6": {"verdict": "na", "by": "rev/beta", "reason": "n/a"}})
            == ["A9-NO-REASON"],
        )
        case(
            "departing from a MUST refuses",
            codes(
                {
                    **good,
                    "CFG-6": {
                        "verdict": "departed",
                        "by": "rev/beta",
                        "reason": "we decided to skip this for now",
                    },
                }
            )
            == ["A10-DEPART-MUST"],
        )
        case(
            "an answer by a developer seat refuses",
            codes({**good, "CFG-6": {**good["CFG-6"], "by": "dev/beta"}}) == ["A11-WRONG-SEAT"],
        )
        case(
            "rev/alpha answering dev/alpha's bead refuses",
            codes({**good, "CFG-6": {**good["CFG-6"], "by": "rev/alpha"}}) == ["A12-SELF-ANSWER"],
        )
        case(
            "a machine item answered by a seat refuses",
            codes(
                {
                    **good,
                    "INV-1:verdict": {
                        "verdict": "met",
                        "by": "rev/beta",
                        "verdict_ref": f"x@{'1' * 40}",
                    },
                }
            )
            == ["A13-MACHINE-ONLY"],
        )
        case(
            "a machine item with another tree's verdict refuses",
            codes(
                {
                    **good,
                    "INV-1:verdict": {
                        "verdict": "met",
                        "by": "bh",
                        "verdict_ref": "probe:stateful@" + "3" * 40,
                    },
                }
            )
            == ["A13-MACHINE-ONLY"],
        )
        case(
            "an unknown verdict refuses",
            codes({**good, "CFG-6": {"verdict": "approved", "by": "rev/beta"}})
            == ["A7-BAD-VERDICT"],
        )

        reason = "operator accepts the per-hive default until bh-t3 lands"
        payload = waiver_payload(ctx.bead, ctx.tree, "CFG-6", ctx.registry, reason)
        op_sig = sign(keys["operator"], reg.namespace, payload, work)
        agent_sig = sign(keys["agent"], reg.namespace, payload, work)
        waived = {
            "verdict": "waived",
            "by": "operator",
            "reason": reason,
            "waiver": {"signature": op_sig},
        }
        case("an operator-signed waiver passes", codes({**good, "CFG-6": waived}) == [])
        case(
            "a waiver signed by an agent key refuses",
            codes({**good, "CFG-6": {**waived, "waiver": {"signature": agent_sig}}})
            == ["A14-BAD-WAIVER"],
        )
        case(
            "a waiver with an edited reason refuses",
            codes({**good, "CFG-6": {**waived, "reason": reason + " and more"}})
            == ["A14-BAD-WAIVER"],
        )
        case(
            "a waiver moved to another item refuses",
            codes({**good, "INV-6": waived}) == ["A14-BAD-WAIVER"],
        )
        other = Context(**{**ctx.__dict__, "tree": "4" * 40})
        # Everything else is re-answered for the other tree; only the copied waiver is stale.
        fresh = {
            **good,
            "INV-1:verdict": {
                **good["INV-1:verdict"],
                "verdict_ref": f"probe:stateful@{other.tree}",
            },
        }
        replay = refusals(reg, _record(other, {**fresh, "CFG-6": waived}), other)
        case(
            "a waiver replayed on another tree refuses",
            [c for c, _ in replay] == ["A14-BAD-WAIVER"],
        )
        case(
            "a waiver with no signature refuses",
            codes({**good, "CFG-6": {**waived, "waiver": {}}}) == ["A14-BAD-WAIVER"],
        )
        case(
            "a machine item cannot be waived, even with an operator signature",
            codes({**good, "INV-1:verdict": {**waived, "by": "bh"}}) == ["A13-MACHINE-ONLY"],
        )
        empty = waiver_payload(ctx.bead, ctx.tree, "CFG-6", ctx.registry, "")
        empty_sig = sign(keys["operator"], reg.namespace, empty, work)
        case(
            "an operator-signed waiver with an empty reason refuses",
            codes(
                {
                    **good,
                    "CFG-6": {**waived, "reason": "", "waiver": {"signature": empty_sig}},
                }
            )
            == ["A14-BAD-WAIVER"],
        )
        wrong_ns = sign(keys["operator"], "bh-other@v1", payload, work)
        case(
            "a waiver signed in another namespace refuses",
            codes({**good, "CFG-6": {**waived, "waiver": {"signature": wrong_ns}}})
            == ["A14-BAD-WAIVER"],
        )

    failed = 0
    for name, ok in results:
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    print(f"{len(results) - failed} of {len(results)} cases pass")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_items = sub.add_parser("items")
    p_items.add_argument("base")
    p_items.add_argument("head")
    p_items.add_argument("--title", default="")
    p_items.add_argument("--label", action="append", default=[])
    p_items.add_argument("--scope-only", action="store_true")
    p_cases = sub.add_parser("cases")
    p_cases.add_argument("--scope-only", action="store_true")
    p_load = sub.add_parser("load")
    p_load.add_argument("--scope-only", action="store_true")
    p_load.add_argument("--retired-gone", action="store_true")
    p_load.add_argument("--after", default="2026-12-21T08:00:00Z")
    p_load.add_argument("--before", default="2026-12-22T08:00:00Z")
    p_plan = sub.add_parser("plan-paths")
    p_plan.add_argument("rev")
    p_plan.add_argument("path")
    p_plan.add_argument("--delete", action="append", default=[])
    sub.add_parser("selftest")
    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return selftest()
    reg = load()
    print(f"# registry {reg.digest}; {len(reg.items)} items; findings: {reg.findings or 'none'}")
    if args.cmd == "items":
        changes = rp.diff(args.base, args.head)
        det = _detectors(args.base, args.head, changes, args.scope_only)
        got = applicable(reg, changes, Bead("", args.title, tuple(args.label)), det)
        for item_id, why in got.items():
            print(f"{item_id} [{reg.items[item_id].answer}]: {', '.join(why)}")
    elif args.cmd == "cases":
        cases(reg, args.scope_only)
    elif args.cmd == "load":
        load_report(reg, args.after, args.before, args.scope_only, args.retired_gone)
    elif args.cmd == "plan-paths":
        plan_paths(reg, args.rev, args.path, args.delete)
    return 0


if __name__ == "__main__":
    sys.exit(main())
