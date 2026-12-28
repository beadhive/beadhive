"""The **contributor** seat — persistent, hive-scoped intelligence about ONE external upstream we
contribute to (Contribution plane, epic bh-uxam). A dedicated AGF role, NOT a one-shot analyst
call: it UNDERSTANDS the external repo and carries two duties.

1. **DOSSIER** — owns a contribution profile (a four-layer read of the upstream's contribution
   norms) that yields an explicit go/no-go signal + authorship strategy BEFORE we plan work. The
   specialized anti-slop reviewer (bh-uxam.5) and the gated PR path (bh-uxam.6) consume it.

2. **OUTBOUND EDITOR** — consumes the external hive's ``outbound:pending`` report queue (staged by
   ``bh report``'s external terminal, bh-p1r4.1), dedupes/aggregates it into a curated, minimal set
   of well-formed issues, and files each upstream as a new issue, never resending by itself,
   behind a publication gate on its exact content that agent seats may not approve.
   contributor : upstream issues :: specialized-reviewer : upstream PRs — the editorial gate
   that keeps our outward footprint from reading as slop.

Read-only re: OUR code and reports (mirrors the analyst contract, but persistent + hive-scoped): it
does not write code or resolve gates. Its ONE write is the gated external publish, and even that is
refused unless the actor is a ``contrib/`` seat (the generalized write-guard,
``guard.publisher_refusal``) AND a human has approved the publication gate.

Dossier storage
---------------
The dossier is structured data keyed by the hive TRIPLET, refreshed when stale. It is persisted in a
dedicated cache store (``$BH_CACHE/contrib-profiles.json``), NOT inlined onto the flow-style
``managed_repos`` config entry: a rich four-layer profile would bloat the fleet registry, and
writing ``config.yaml`` collides with the control-plane partitioning (managed_repos is the
director's fleet partition — the contributor must not mutate it). Keying by ``registry.hive_key``
mirrors the
``metadata`` cache precedent (structured per-hive data, refreshed when stale).

Provenance / typer-free core: this module owns the DECISIONS (posture detection, verdict, queue,
gated publish) and returns ``(exit, error, …)`` tuples; ``cli`` renders. All bd writes go through
sanctioned beads-native primitives with ``--actor`` provenance.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import unicodedata
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from . import bd, bd_cli, config, guard, registry
from .state import OUTBOUND_PENDING, PUBLISH_APPROVED, is_outbound_candidate
from .work_guards import names_a_seat

# ---------------------------------------------------------------------------
# AI-PR posture — layer 4 of the dossier
# ---------------------------------------------------------------------------

# The upstream's stance on AI-authored contributions, deliberately a small closed set. A "no AI PRs"
# repo yields a NO-GO verdict — an explicit advisory to a human, NOT a silent proceed and NOT an
# auto-block.
POSTURE_WELCOME = "welcome"  # AI-assisted contributions explicitly welcomed
POSTURE_RESTRICTED = "restricted"  # allowed WITH disclosure / conditions
POSTURE_FORBIDDEN = "forbidden"  # AI-generated PRs not accepted → NO-GO
POSTURE_UNKNOWN = "unknown"  # unstated — conservative advisory GO

VERDICT_GO = "GO"
VERDICT_NO_GO = "NO-GO"

# Case-insensitive needles mined from the upstream's contribution text. Kept small + advisory —
# precision is not safety-critical (the verdict is advice to a human, never an auto-block).
_FORBIDDEN_NEEDLES = (
    "no ai-generated",
    "no ai generated",
    "not accept ai",
    "do not accept ai",
    "don't accept ai",
    "no ai contributions",
    "no ai prs",
    "no ai pull requests",
    "ai-generated ... rejected",
    "no llm-generated",
    "no llm generated",
    "prohibit ai",
    "ban ai",
    "ai is not allowed",
)
_RESTRICTED_NEEDLES = (
    "disclose",
    "ai-assisted",
    "ai assisted",
    "must be reviewed",
    "allowed if",
    "with attribution",
)
_WELCOME_NEEDLES = (
    "ai contributions welcome",
    "ai-assisted contributions welcome",
    "we welcome ai",
    "ai is welcome",
)


def detect_ai_posture(text: str) -> str:
    """The upstream's AI-PR posture inferred from its combined contribution text (CONTRIBUTING /
    PR template / CoC). FORBIDDEN wins over every other signal (fail-safe toward NO-GO); then an
    explicit WELCOME; then a RESTRICTED (disclosure) signal; else UNKNOWN. Advisory — the caller
    surfaces it to a human, never auto-acts on it."""
    low = (text or "").lower()
    if any(n in low for n in _FORBIDDEN_NEEDLES):
        return POSTURE_FORBIDDEN
    if any(n in low for n in _WELCOME_NEEDLES):
        return POSTURE_WELCOME
    if any(n in low for n in _RESTRICTED_NEEDLES):
        return POSTURE_RESTRICTED
    return POSTURE_UNKNOWN


def verdict_for(posture: str) -> str:
    """The go/no-go signal for a posture: a FORBIDDEN ("no AI PRs") upstream yields NO-GO (an
    explicit advisory), everything else GO. NO-GO is advice to a human — not an auto-block."""
    return VERDICT_NO_GO if posture == POSTURE_FORBIDDEN else VERDICT_GO


def authorship_strategy_for(posture: str) -> str:
    """The recommended authorship strategy for a posture — how a contribution should be authored so
    it clears the upstream's bar (the actionable half of the go/no-go decision)."""
    return {
        POSTURE_FORBIDDEN: (
            "NO-GO: upstream does not accept AI-generated contributions. Do NOT open AI-authored "
            "PRs/issues here — advise a human to decide before any contribution."
        ),
        POSTURE_RESTRICTED: (
            "GO with disclosure: AI-assisted work is allowed under conditions. Human reviews + "
            "signs off, disclose AI assistance per CONTRIBUTING, honor DCO sign-off."
        ),
        POSTURE_WELCOME: (
            "GO: AI-assisted contributions welcomed. Still human-reviewed with DCO sign-off where "
            "required."
        ),
        POSTURE_UNKNOWN: (
            "GO (advisory): posture unstated — default to human-authored + disclosed and confirm "
            "with a maintainer before scaling contributions."
        ),
    }.get(posture, "GO (advisory): confirm the upstream's AI-PR posture with a maintainer.")


# ---------------------------------------------------------------------------
# Layer 1 — explicit requirements (mechanically detectable from the upstream clone)
# ---------------------------------------------------------------------------

# {requirement key: candidate paths under the upstream repo root, first hit wins}. Read from the
# local fork/clone working tree — offline, no network, unit-testable against a fixture dir.
_REQUIREMENT_FILES: dict[str, tuple[str, ...]] = {
    "contributing": ("CONTRIBUTING.md", ".github/CONTRIBUTING.md", "docs/CONTRIBUTING.md"),
    "pr_template": (
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/pull_request_template.md",
        "docs/pull_request_template.md",
        "PULL_REQUEST_TEMPLATE.md",
    ),
    "issue_template": (
        ".github/ISSUE_TEMPLATE.md",
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/ISSUE_TEMPLATE",
    ),
    "code_of_conduct": ("CODE_OF_CONDUCT.md", ".github/CODE_OF_CONDUCT.md"),
}

# Config/marker files that, when present, evidence a style/lint/format or CI regime.
_STYLE_MARKERS = (
    ".editorconfig",
    ".pre-commit-config.yaml",
    ".ruff.toml",
    ".eslintrc",
    ".eslintrc.json",
    ".prettierrc",
    "rustfmt.toml",
)

# Text needles that evidence a DCO / Developer-Certificate-of-Origin sign-off requirement.
_DCO_NEEDLES = ("signed-off-by", "developer certificate of origin", "dco", "sign-off")


def read_upstream_files(root: str | Path) -> dict[str, str]:
    """Read the layer-1 contribution artifacts + style/CI markers present under an upstream clone
    ``root`` into ``{relpath: content}`` (a directory marker maps to ``""``). The mechanical input
    to :func:`scan_requirements` — a pure filesystem read, injectable in tests. Missing paths are
    simply absent from the map; a read error skips the file (best-effort)."""
    base = Path(root)
    out: dict[str, str] = {}
    candidates: list[str] = []
    for paths in _REQUIREMENT_FILES.values():
        candidates.extend(paths)
    candidates.extend(_STYLE_MARKERS)
    candidates.append(".github/workflows")
    for rel in candidates:
        p = base / rel
        try:
            if p.is_dir():
                out[rel] = ""
            elif p.is_file():
                out[rel] = p.read_text(errors="replace")
        except OSError:
            continue
    return out


def _first_present(files: dict[str, str], paths: tuple[str, ...]) -> str:
    """The first candidate path present in ``files`` (an empty-string value still counts as
    present — it's a detected directory marker), or ``""`` when none is."""
    for path in paths:
        if path in files:
            return path
    return ""


def scan_requirements(files: dict[str, str]) -> dict:
    """Layer 1 of the dossier: the explicit contribution requirements detectable from ``files``
    (a ``{relpath: content}`` map, e.g. from :func:`read_upstream_files`). Reports which artifact
    satisfied each requirement (path or ``""``) plus booleans for DCO sign-off, style/lint, and
    CI — the concrete checklist the reviewer/PR path consult."""
    contributing_path = _first_present(files, _REQUIREMENT_FILES["contributing"])
    contributing_text = files.get(contributing_path, "").lower() if contributing_path else ""
    has_dco = any(n in contributing_text for n in _DCO_NEEDLES) or any(
        "dco" in k.lower() for k in files
    )
    has_style = any(m in files for m in _STYLE_MARKERS)
    has_ci = ".github/workflows" in files
    return {
        "contributing": contributing_path,
        "pr_template": _first_present(files, _REQUIREMENT_FILES["pr_template"]),
        "issue_template": _first_present(files, _REQUIREMENT_FILES["issue_template"]),
        "code_of_conduct": _first_present(files, _REQUIREMENT_FILES["code_of_conduct"]),
        "dco_sign_off": has_dco,
        "style_lint_format": has_style,
        "test_and_ci": has_ci,
    }


def _requirements_text(files: dict[str, str]) -> str:
    """The combined text of the contribution-governing artifacts (CONTRIBUTING / PR template /
    CoC) — the corpus :func:`detect_ai_posture` mines for the layer-4 AI-PR posture."""
    keys: list[str] = []
    for req in ("contributing", "pr_template", "code_of_conduct"):
        path = _first_present(files, _REQUIREMENT_FILES[req])
        if path:
            keys.append(path)
    return "\n".join(files.get(k, "") for k in keys)


# ---------------------------------------------------------------------------
# Dossier model + storage
# ---------------------------------------------------------------------------

_STORE_FILENAME = "contrib-profiles.json"
_TIMESTAMP_FMT = "%Y-%m-%dT%H:%M:%SZ"
# Default staleness backstop for a dossier: 7 days (upstream norms drift slowly). Config-free —
# the dossier is advisory, so a coarse default is fine; refresh via `contrib-profile build`.
DEFAULT_TTL_SECONDS = 7 * 24 * 3600


@dataclass
class Dossier:
    """A four-layer contribution profile for one external upstream, keyed by the hive triplet.

    Layers: (1) ``requirements`` — explicit, mechanically-detected contribution requirements;
    (2) ``conventions`` — historical conventions mined from merged PRs (seat-enriched);
    (3) ``pushback`` — recurring maintainer push-back patterns (seat-enriched); (4) the AI-PR
    ``posture`` → explicit ``verdict`` (GO/NO-GO) + ``authorship_strategy``. Layers 2-3 are seeded
    empty by the mechanical build and enriched by the contributor seat's PR-history reading."""

    hive: str  # registry.hive_key triplet
    upstream: str  # the upstream owner/repo this dossier profiles
    built_at: str
    requirements: dict = field(default_factory=dict)
    conventions: list[str] = field(default_factory=list)
    pushback: list[str] = field(default_factory=list)
    posture: str = POSTURE_UNKNOWN
    verdict: str = VERDICT_GO
    authorship_strategy: str = ""
    notes: str = ""


_DOSSIER_FIELDS = frozenset(f.name for f in fields(Dossier))


def _now() -> str:
    return datetime.now(UTC).strftime(_TIMESTAMP_FMT)


def _store_path() -> Path:
    return config.cache_dir() / _STORE_FILENAME


def _load_store() -> dict:
    """The whole ``{hive_key: dossier-dict}`` store, or ``{}`` when absent/unparseable."""
    path = _store_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def store_dossier(dossier: Dossier) -> None:
    """Persist ``dossier`` under its hive key, atomically (temp + replace) so a reader never sees a
    half-file. Merges into the existing store (other hives' dossiers are preserved)."""
    store = _load_store()
    store[dossier.hive] = asdict(dossier)
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp"
    tmp.write_text(json.dumps(store, indent=2))
    tmp.replace(path)


def load_dossier(hive_key: str) -> Dossier | None:
    """The stored dossier for ``hive_key`` (the triplet), or ``None`` when none is stored / the
    record is malformed. Unknown extra keys are ignored so a forward-compatible store loads."""
    rec = _load_store().get(hive_key)
    if not isinstance(rec, dict):
        return None
    try:
        return Dossier(**{k: rec[k] for k in _DOSSIER_FIELDS if k in rec})
    except TypeError:
        return None


def _age_seconds(built_at: str | None) -> float:
    if not built_at:
        return float("inf")
    try:
        dt = datetime.strptime(built_at, _TIMESTAMP_FMT).replace(tzinfo=UTC)
    except ValueError:
        return float("inf")
    return (datetime.now(UTC) - dt).total_seconds()


def is_stale(dossier: Dossier | None, ttl: float = DEFAULT_TTL_SECONDS) -> bool:
    """Whether ``dossier`` should be rebuilt: absent, or older than ``ttl`` seconds. ``ttl<0``
    never expires; ``ttl==0`` always rebuilds."""
    if dossier is None:
        return True
    if ttl < 0:
        return False
    return _age_seconds(dossier.built_at) >= ttl


# ---------------------------------------------------------------------------
# Dossier build
# ---------------------------------------------------------------------------


def _upstream_of(entry) -> str:
    """The upstream ``owner/repo`` a contribution-target hive profiles: the explicit ``upstream``
    field (forks + external hives record it), else ``org/repo`` as a best effort."""
    up = str((entry or {}).get("upstream") or "")
    if up:
        return up
    return f"{entry.get('org', '')}/{entry.get('repo', '')}"


def build_dossier(hive: str, cfg=None, reader=read_upstream_files) -> Dossier:
    """Build (or refresh) the contribution dossier for ``hive`` and return it — the mechanical
    scaffold the contributor seat then enriches.

    Reads the upstream clone's layer-1 artifacts via ``reader`` (injectable for tests), detects the
    layer-4 AI-PR posture, and derives the explicit verdict + authorship strategy. Layers 2-3
    (historical conventions, push-back patterns) are seeded empty — they require the seat's
    PR-history reading. Does NOT persist; the caller stores it (so it can preview first)."""
    cfg = cfg if cfg is not None else config.load()
    entry = registry.resolve_hive(cfg, hive)  # raises typer.Exit on no/ambiguous match
    files = reader(registry.hive_dir(entry))
    requirements = scan_requirements(files)
    posture = detect_ai_posture(_requirements_text(files))
    return Dossier(
        hive=registry.hive_key(entry),
        upstream=_upstream_of(entry),
        built_at=_now(),
        requirements=requirements,
        conventions=[],
        pushback=[],
        posture=posture,
        verdict=verdict_for(posture),
        authorship_strategy=authorship_strategy_for(posture),
    )


def render_dossier(dossier: Dossier) -> str:
    """A human-readable rendering of a dossier (what ``contrib-profile show`` prints)."""
    r = dossier.requirements or {}

    def mark(v) -> str:
        return "✓" if v else "✗"

    lines = [
        f"# Contribution dossier — {dossier.hive}",
        f"upstream: {dossier.upstream}",
        f"built:    {dossier.built_at}",
        "",
        f"verdict:  {dossier.verdict}  (AI-PR posture: {dossier.posture})",
        f"strategy: {dossier.authorship_strategy}",
        "",
        "## Layer 1 — explicit requirements",
        f"  {mark(r.get('contributing'))} CONTRIBUTING          {r.get('contributing') or '—'}",
        f"  {mark(r.get('pr_template'))} PR template           {r.get('pr_template') or '—'}",
        f"  {mark(r.get('issue_template'))} issue template        {r.get('issue_template') or '—'}",
        f"  {mark(r.get('code_of_conduct'))} code of conduct     {r.get('code_of_conduct') or '—'}",
        f"  {mark(r.get('dco_sign_off'))} DCO / sign-off",
        f"  {mark(r.get('style_lint_format'))} style / lint / format",
        f"  {mark(r.get('test_and_ci'))} test-and-CI",
        "",
        f"## Layer 2 — historical conventions ({len(dossier.conventions)})",
        *(f"  - {c}" for c in dossier.conventions),
        f"## Layer 3 — push-back patterns ({len(dossier.pushback)})",
        *(f"  - {p}" for p in dossier.pushback),
    ]
    if not dossier.conventions and not dossier.pushback:
        lines.append("  (seat-enriched from merged-PR history — none recorded yet)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Outbound editor — queue, dedupe, gated publish
# ---------------------------------------------------------------------------

# The publication gate is bh's own: a `human` gate whose whole text is bd's ad-hoc wrapper around
# :func:`_publish_gate_reason` with the content's digest, approved by a close reason,
# before an outbound bead is filed upstream. A gate that only mentions the marker is somebody
# else's.
PUBLISH_GATE_MARKER = "bh:publish"
_PUBLISH_GATE_TYPE = "human"
# The close reason every refusal names. The only other wording that counts is `approved by <name>`,
# nothing after the name. Stricter than the review gates' rule, since a push cannot be taken back.
_APPROVE_REASON = "approved"
_APPROVED_BY = re.compile(r"approved by [^\s,;:]+")
# Closing a gate with this says it no longer stands for anything: neither approval nor refusal.
_SUPERSEDED = "superseded"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_GATE_ID = re.compile(r"[A-Za-z0-9_.-]+")
# GitHub's own limits, in characters.
_TITLE_LIMIT, _BODY_LIMIT = 256, 65536
# Unicode's Default_Ignorable_Code_Point ranges (DerivedCoreProperties); unicodedata lacks it.
_DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
# Marks with no glyph of their own that are not default-ignorable: Unicode's invisible stackers
# (IndicSyllabicCategory), the Tifinagh consonant joiner, and the object replacement character.
_UNSEEN_MARKS = frozenset(
    {0x1039, 0x17D2, 0x1A60, 0x2D7F, 0xAAF6, 0xFFFC, 0x10A3F, 0x11133, 0x113D0, 0x1193E}
    | {0x11A47, 0x11A99, 0x11D97, 0x11F42}
)
_UNSEEN_ELSEWHERE = (
    "another host can't see this send until bead state is synced, so publish from one host only. "
    "A normal hive sync also pushes this repository's unpushed code commits"
)
_UNSEEN_PULL_ONLY = (
    "this hive is pull-only, so bh never pushes its bead state and another host never sees this "
    "send: publish from this host only"
)


def _is_publish_approval(gate: dict) -> bool:
    reason = str(gate.get("close_reason") or "").strip().lower()
    return reason == _APPROVE_REASON or _APPROVED_BY.fullmatch(reason) is not None


def _publish_gate_reason(bead: str, digest: str = "") -> str:
    """The gate's text; ``digest`` names the content the approval is for. A gate without one
    predates that and approves nothing."""
    reason = f"{PUBLISH_GATE_MARKER} {bead} — human publication gate (external upstream)"
    return f"{reason} content sha256:{digest}" if digest else reason


def _gate_digest(gate: dict, bead: str) -> str | None:
    """The content digest bh's publication gate for ``bead`` carries, ``""`` for one that
    predates digests, or None when the gate is not bh's."""
    if gate.get("issue_type") != "gate" or gate.get("await_type") != _PUBLISH_GATE_TYPE:
        return None
    head = f"Ad-hoc gate blocking {bead}\n\nReason: {_publish_gate_reason(bead)}"
    text = str(gate.get("description") or "")
    if text == head:
        return ""
    digest = text.removeprefix(f"{head} content sha256:")
    return digest if digest != text and _DIGEST.fullmatch(digest) else None


# -- what a publication sends (bh-09jscw) -----------------------------------------------------
# bh computes the payload, the human approves exactly it, and only it is sent. Labels are built
# from the bead's type and priority alone (an allow-list): none of the bead's own labels leaves.

_CONTENT_HEADER = "bh:publish content"
_WARNING_HEADER = "bh:publish warnings"
_DIGESTS_PREFIX = "field digests: "
_PRIORITY_NAMES = {0: "critical", 1: "high", 2: "medium", 3: "low", 4: "none"}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PRIVATE_HOST = re.compile(
    r"(?<![\w.-])(?:localhost|(?:[\w-]+\.)+(?:local|lan|internal|corp|home\.arpa|ts\.net)"
    r"|10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2})(?![\w-]|\.\w)",
    re.IGNORECASE,
)
_LEAK_NAMES = {
    "bead_id": "bead id",
    "branch": "work branch",
    "private_label": "internal label",
    "seat": "seat name",
    "path": "host path",
    "closing_keyword": "keyword that closes an issue",
}


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def _same_script(mark: str, other: str) -> bool:
    """Whether ``other`` is of ``mark``'s script, by the first word of their Unicode names."""
    name = unicodedata.name(other, "")
    return name.split(" ", 1)[0] == unicodedata.name(mark, "?").split(" ", 1)[0]


def _joins(text: str, at: int) -> bool:
    """Whether the invisible joiner at ``at`` stands between two letters of its own script, which
    is how Khmer, Burmese and the like are written. Vowel and other marks of that script may
    stand between the letter before and the joiner (the Burmese kinzi)."""
    mark = text[at]
    before = at - 1
    while (
        before >= 0
        and ord(text[before]) not in _UNSEEN_MARKS
        and unicodedata.category(text[before]).startswith("M")
        and _same_script(mark, text[before])
    ):
        before -= 1
    return all(
        0 <= i < len(text)
        and unicodedata.category(text[i]).startswith("L")
        and _same_script(mark, text[i])
        for i in (before, at + 1)
    )


def _hidden(text: str, at: int) -> bool:
    """Whether the character at ``at`` would reach the approver's eyes as nothing or a blank:
    default-ignorable, format, a space or line break other than the plain ones, private-use or
    unassigned, or a symbol or letter Unicode itself names blank or filler. One emoji
    presentation selector straight after a symbol is ordinary text."""
    ch = text[at]
    if ch in " \n\t":
        return False
    if ch == "\ufe0f" and at and unicodedata.category(text[at - 1]) == "So":
        return _hidden(text, at - 1)
    code = ord(ch)
    if code in _UNSEEN_MARKS:
        return code == 0xFFFC or not _joins(text, at)
    if any(low <= code <= high for low, high in _DEFAULT_IGNORABLE):
        return True
    if unicodedata.category(ch) in ("Cf", "Co", "Cn", "Zs", "Zl", "Zp"):
        return True
    return bool({"BLANK", "FILLER", "NULL"} & set(unicodedata.name(ch, "").split()))


def _visible(text: str) -> str:
    """``text`` with every hidden character written as ``<U+XXXX>``."""
    return "".join(f"<U+{ord(ch):04X}>" if _hidden(text, i) else ch for i, ch in enumerate(text))


@dataclass(frozen=True)
class Payload:
    """Exactly what a new public issue would be made of."""

    repo: str  # "owner/name" on github.com
    title: str
    body: str
    labels: tuple[str, ...]

    def fields(self) -> dict[str, object]:
        return {
            "repository": self.repo,
            "title": self.title,
            "body": self.body,
            "labels": list(self.labels),
        }

    @property
    def digest(self) -> str:
        return _sha(self.fields())

    def field_digests(self) -> dict[str, str]:
        return {name: _sha(value)[:12] for name, value in self.fields().items()}

    def text(self) -> str:
        """The content as plain text. Title and body lines carry ``| `` so that bead text cannot
        pass for one of the headings."""

        def quoted(text: str) -> str:
            return "\n".join(f"| {line}" for line in _visible(text).split("\n"))

        return "\n".join(
            [
                f"Repository: https://github.com/{self.repo}",
                f"Labels: {', '.join(self.labels) or '(none)'}",
                "Title:",
                quoted(self.title),
                "Body:",
                quoted(self.body),
            ]
        )

    def comment(self) -> str:
        """The gate comment the human reads. It is one code block: ``bd show`` renders markdown,
        which would otherwise hide or rewrite parts of the text (a comment, a link, a backtick).
        No ``| `` line can close the block."""
        digests = " ".join(f"{name}={value}" for name, value in self.field_digests().items())
        return "\n".join(
            [
                f"{_CONTENT_HEADER}: approving this gate lets bh create ONE public issue with "
                "exactly this.",
                "",
                "```text",
                self.text(),
                "",
                f"{_DIGESTS_PREFIX}{digests}",
                "```",
            ]
        )


def outbound_payload(data: dict, repo: str) -> Payload:
    """The payload of bead ``data`` (``bd show --json``) for ``repo``."""
    priority = _PRIORITY_NAMES.get(data.get("priority"), "medium")
    kind = str(data.get("issue_type") or "")
    return Payload(
        repo=repo,
        title=str(data.get("title") or "").replace("\r\n", "\n"),
        body=str(data.get("description") or "").replace("\r\n", "\n"),
        labels=tuple(([f"type::{kind}"] if kind else []) + [f"priority::{priority}"]),
    )


def unshowable(payload: Payload) -> str:
    """Why the payload cannot be shown faithfully to the approver, or ``""``: a terminal obeys
    a control character instead of printing it."""
    if not payload.title.strip() or "\n" in payload.title:
        return "the title must be one non-empty line"
    for name, text in (("title", payload.title), ("body", payload.body)):
        if any(unicodedata.category(ch) == "Cc" and ch not in "\n\t" for ch in text):
            return f"the {name} holds control characters that a terminal would hide or obey"
    return ""


def _place(text: str, offset: int) -> str:
    before = text[:offset]
    return f"line {before.count(chr(10)) + 1} column {offset - before.rfind(chr(10))}"


def scan_payload(payload: Payload, policy, sanitizer) -> tuple[list[str], list[str]]:
    """``(secrets, warnings)``. A real token shape refuses and is named by field and position,
    never by its text. A warning names the field and the text the approver should look at."""
    from .intake_services import find_leaks
    from .modules.intake.contracts import LeakKind

    secrets: list[str] = []
    warnings: list[str] = []
    for name, text in (("title", payload.title), ("body", payload.body)):
        found = find_leaks(text, policy, sanitizer=sanitizer)
        for f in found:
            if f.kind in (LeakKind.SECRET, LeakKind.NO_SANITIZER):
                secrets.append(f"{name} {_place(text, max(f.start, 0))}")
        seen = [(_LEAK_NAMES[f.kind.value], f.match) for f in found if f.kind.value in _LEAK_NAMES]
        seen += [("email address", m.group(0)) for m in _EMAIL.finditer(text)]
        seen += [("private host", m.group(0)) for m in _PRIVATE_HOST.finditer(text)]
        seen += [
            ("invisible character", f"U+{ord(ch):04X}")
            for i, ch in enumerate(text)
            if _hidden(text, i)
        ]
        warnings += [
            f"{name}: {kind} `{_visible(match[:120])}`" for kind, match in dict.fromkeys(seen)
        ]
    return secrets, warnings


def list_outbound(cwd) -> list[dict]:
    """The external hive's ``outbound:pending`` queue — staged outbound candidates not yet filed
    upstream (``publish:approved``). Keyed on the shared ``state`` vocabulary, filtered by
    :func:`state.is_outbound_candidate`. Empty on a read failure."""
    rows = (
        bd_cli.routes(cwd).issue_list(label=OUTBOUND_PENDING, status="open", label_first=True) or []
    )
    if not isinstance(rows, list):
        return []
    return [r for r in rows if is_outbound_candidate(r.get("labels"))]


def outbound_queue(cwd, threshold: float = 0.5) -> dict:
    """The ``{rows, dupes}`` payload for the outbound editor: the ``outbound:pending`` queue plus
    the ``bd find-duplicates`` pairs touching it — the seat's input for aggregating related items
    into a curated, minimal set before publish. Reuses the beads-native dedupe (never reimplements
    it), same shape as the intake inbox."""
    from . import triage  # lazy: reuse the shared bd find-duplicates helpers (DRY)

    rows = list_outbound(cwd)
    ids = [r.get("id") for r in rows]
    pairs = triage.dupes_touching(triage.find_dupes(cwd, threshold=threshold), ids)
    return {"rows": rows, "dupes": pairs}


def _bead_gates(bead, cwd) -> list[dict] | None:
    """Every gate whose description names ``bead`` (open + resolved), or None when the list could
    not be read — never "no gates", which would pass an open one. Owned here to keep this module
    off the work-plane import path; shares the ANCHORED matcher (``bd.names_bead``, bh-1vvdp)."""
    gates = bd_cli.routes(cwd).listed_gates(include_resolved=True)
    if gates is None:
        return None
    return [g for g in gates if bd.names_bead(g.get("description"), bead)]


def _is_open(gate: dict) -> bool:
    return gate.get("status") != "closed"


def _created(gate: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(gate["created_at"]).astimezone(UTC)
    except (KeyError, TypeError, ValueError):
        return None


def _newest(gates: list[dict]) -> dict | None:
    """The one gate created after all the others, or None when there is no such gate."""
    if len(gates) == 1:
        return gates[0]
    dated = [(when, g) for g in gates if (when := _created(g)) is not None]
    if len(dated) != len(gates):
        return None
    latest = max(when for when, _gate in dated)
    newest = [gate for when, gate in dated if when == latest]
    return newest[0] if len(newest) == 1 else None


def _later_marked(gates: list[dict], decider: dict) -> list[dict]:
    """Those of ``gates`` that carry the publication marker and are not known to be older than
    ``decider``: bh's text with something changed or appended, or a note about publishing."""
    since = _created(decider)
    return [
        g
        for g in gates
        if PUBLISH_GATE_MARKER in str(g.get("description") or "").lower()
        and (since is None or (when := _created(g)) is None or when >= since)
    ]


def _unread_gates(bead: str) -> str:
    return (
        f"the gates of {bead} could not be read (`bd gate list --all`) — an open gate may be "
        "among them, so nothing was done"
    )


def publication_target(cwd) -> tuple[str, str]:
    """``(owner/name, "")`` from the store's GitHub settings, or ``("", why not)``."""
    rows = bd_cli.routes(cwd).config_list()
    if not isinstance(rows, dict):
        return "", "the store's GitHub settings could not be read (`bd config list`)"
    url = str(rows.get("github.url") or "").rstrip("/")
    if url not in ("", "https://api.github.com", "https://github.com"):
        return "", f"publication goes to github.com only; this store sets github.url to {url}"
    owner, name = str(rows.get("github.owner") or ""), str(rows.get("github.repo") or "")
    repo = f"{owner}/{name}" if owner and name else str(rows.get("github.repository") or "")
    if not _REPOSITORY.fullmatch(repo) or {".", ".."} & set(repo.split("/")):
        return "", (
            "the store names no upstream repository — set it with "
            "`bd config set github.owner <owner>` and `bd config set github.repo <name>`"
        )
    return repo, ""


def _ignored_variables(repo: str) -> list[str]:
    """A note for each GITHUB_* variable that names another repository than the store does."""
    owner, name = repo.split("/", 1)
    wanted = {"GITHUB_OWNER": owner, "GITHUB_REPO": name, "GITHUB_REPOSITORY": repo}
    return [
        f"{variable} says `{os.environ[variable]}` and is ignored: the store's "
        f"github.owner/repo counts ({repo})"
        for variable, value in wanted.items()
        if os.environ.get(variable) and os.environ[variable].lower() != value.lower()
    ]


def _sendable(cwd, data: dict) -> tuple[Payload | None, list[str], str]:
    """``(payload, warnings, refusal)`` for bead ``data`` as it is now."""
    bead = str(data.get("id"))
    if str(data.get("status")) == "closed":
        return None, [], f"{bead} is closed — only an open bead is filed upstream"
    if ref := str(data.get("external_ref") or ""):
        return (
            None,
            [],
            (
                f"{bead} already points at {ref}: updating an issue isn't supported yet, bh only "
                "creates a new one. Edit the issue upstream."
            ),
        )
    repo, error = publication_target(cwd)
    if error:
        return None, [], error
    payload = outbound_payload(data, repo)
    if reason := unshowable(payload):
        return None, [], f"{bead} cannot be published: {reason}"
    for name, text, limit in (
        ("title", payload.title, _TITLE_LIMIT),
        ("body", payload.body, _BODY_LIMIT),
    ):
        if len(text) > limit:
            over = f"the {name} has {len(text)} characters and GitHub allows {limit}"
            return None, [], f"{bead} cannot be published: {over}"
    from .adapters.intake import ScrubSanitizer
    from .intake_services import leak_policy

    secrets, warnings = scan_payload(payload, leak_policy(config.load()), ScrubSanitizer())
    warnings += _ignored_variables(repo)
    if not _pushes_by_itself(cwd):
        warnings.append(_UNSEEN_PULL_ONLY if _pull_only(cwd) else _UNSEEN_ELSEWHERE)
    if secrets:
        return (
            None,
            [],
            (
                f"{bead} holds what looks like a token or key at: {', '.join(secrets)} — "
                "take it out (and rotate it if it was real); nothing was opened or sent"
            ),
        )
    return payload, warnings, ""


def _resolve_command(cwd, gate_id, reason: str) -> str:
    return f"`bd -C {cwd} gate resolve {gate_id} --reason {reason}`"


def _waiting(cwd, bead: str, gate_id, lead: str, payload: Payload, warnings: list[str]) -> str:
    warned = "".join(f"\n    - {warning}" for warning in warnings)
    if warned:
        warned = f"\n  Warning, read before approving:{warned}"
    return (
        f"{lead}{warned}\nWhat would be made public:\n\n{payload.text()}\n\n"
        f"  The same is on the gate: `bd -C {cwd} show {gate_id}`\n"
        "  Approving makes this text public, and that cannot be taken back. Only a person may "
        "approve it, not the agent that asked for the publication.\n"
        f"  A person approves with {_resolve_command(cwd, gate_id, _APPROVE_REASON)}; then run "
        f"`{config.BINARY_ALIAS} contrib publish` for {bead} again."
    )


def _comments_on(cwd, gate_id) -> list[str] | None:
    rows = bd_cli.routes(cwd).comment_rows(str(gate_id))
    if not isinstance(rows, list):
        return None
    return [str(row.get("text") or "") for row in rows]


def _content_of(texts: list[str]) -> list[str]:
    return [t for t in texts if t.startswith(_CONTENT_HEADER)]


def _shown(cwd, gate_id) -> list[str] | None:
    """The content comments on a gate, None when they could not be read."""
    texts = _comments_on(cwd, gate_id)
    return None if texts is None else _content_of(texts)


def _show_on(cwd, gate_id, payload: Payload, warnings: list[str], actor: str) -> str:
    """Put the content and the warnings on an open gate unless they are there, and why it cannot
    be approved."""
    texts = _comments_on(cwd, gate_id)
    if texts is None:
        return f"the content shown on gate {gate_id} could not be read"
    shown = _content_of(texts)
    if any(text != payload.comment() for text in shown):
        return (
            f"gate {gate_id} shows other content than it would approve — resolve it with "
            f"{_resolve_command(cwd, gate_id, _SUPERSEDED)} and run publish again"
        )
    wanted = [payload.comment()]
    if warnings:
        listed = "\n".join(f"- {warning}" for warning in warnings)
        wanted.append(f"{_WARNING_HEADER}: read before approving\n{listed}")
    for text in wanted:
        if text in texts:
            continue
        res = bd_cli.routes(cwd).comment_add_document(str(gate_id), text, author=actor, actor=actor)
        if res.returncode:
            return (
                f"gate {gate_id} does not show its content yet ({bd.err_line(res)}) — do not "
                "approve it; run publish again"
            )
    return ""


def _changed_since(cwd, gate: dict, payload: Payload) -> str:
    """Which fields differ from what ``gate`` showed."""
    shown = _shown(cwd, gate.get("id")) or []
    lines = shown[-1].split("\n") if shown else []
    last = next((ln for ln in reversed(lines) if ln.startswith(_DIGESTS_PREFIX)), "")
    old = dict(part.split("=", 1) for part in last.removeprefix(_DIGESTS_PREFIX).split())
    changed = [name for name, value in payload.field_digests().items() if old.get(name) != value]
    return ", ".join(changed) if old and changed else "its content"


def _stale_line(cwd, gate: dict, bead: str, payload: Payload) -> str:
    if not _gate_digest(gate, bead):
        return f"gate {gate['id']} predates content binding and approves nothing."
    return (
        f"{_changed_since(cwd, gate, payload)} changed since gate {gate['id']} was opened; it "
        "approves the old text only."
    )


def _gate_events(cwd, gate_id: str) -> list[dict]:
    """The gate's events (who did what, when); raises when they cannot be read."""
    from . import engine

    if not _GATE_ID.fullmatch(gate_id):
        raise RuntimeError("unusable gate id")
    query = f"SELECT actor, event_type, created_at FROM events WHERE issue_id = '{gate_id}'"
    return engine.get_engine(config.load()).query_rows(cwd, query)


def _approver_refusal(cwd, gate: dict, actor: str) -> str:
    """Why the approval on ``gate`` does not count, or ``""``. bh cannot prove who resolved a
    gate; it refuses the names it can tell are agents, and an approval it cannot attribute."""
    gate_id = str(gate.get("id"))
    try:
        events = [
            e
            for e in _gate_events(cwd, gate_id)
            if e.get("event_type") in ("closed", "status_changed")
        ]
    except RuntimeError:
        events = []
    latest = max((str(e.get("created_at")) for e in events), default="")
    closing = [e for e in events if str(e.get("created_at")) == latest]
    if closing and all(e.get("event_type") == "closed" for e in closing):
        names = [str(e.get("actor") or "") for e in closing]
    else:
        names = [""]
    reason = str(gate.get("close_reason") or "").strip()
    if reason.lower().startswith("approved by "):
        names.append(reason.split()[-1])
    asked = {actor.lower(), str(gate.get("created_by") or "").lower()} - {""}
    for name in names:
        if not name:
            who = (
                "bh cannot read who resolved it (gate events do not travel between hosts, so "
                "approve on the host that publishes)"
            )
        elif names_a_seat(name.lower()):
            who = f"it names the agent seat {name}"
        elif name.lower() in asked:
            who = f"it names {name}, who asked for the publication"
        else:
            continue
        return (
            f"gate {gate_id}'s approval does not count: {who}, and only a person may approve. "
            f"`bd -C {cwd} reopen {gate_id}`, then a person approves it."
        )
    return ""


def publication_refusal(bead: str, cwd, payload: Payload, warnings: list[str], actor: str) -> str:
    """Why ``payload`` must not be filed for ``bead`` yet, or ``""``. A human has to have
    approved exactly this content, on the newest of bh's publication gates, with no other gate
    open. With no gate for it, one is opened and shown; a declined content is not asked again."""
    gates = _bead_gates(bead, cwd)
    if gates is None:
        return _unread_gates(bead)
    own = [g for g in gates if _gate_digest(g, bead) is not None]
    if waiting := [g for g in own if _is_open(g)]:
        for gate in waiting:
            if _gate_digest(gate, bead) != payload.digest:
                return (
                    f"{_stale_line(cwd, gate, bead, payload)}\n  Close it with "
                    f"{_resolve_command(cwd, gate['id'], _SUPERSEDED)} and run publish again."
                )
        gate_id = waiting[0]["id"]
        return _show_on(cwd, gate_id, payload, warnings, actor) or _waiting(
            cwd, bead, gate_id, f"{bead}'s publication gate {gate_id} is open.", payload, warnings
        )

    same = [
        g
        for g in own
        if _gate_digest(g, bead) == payload.digest
        and str(g.get("close_reason") or "").strip().lower() != _SUPERSEDED
    ]
    decider = _newest(own) if own else None
    notes: list[str] = []
    if same:
        latest = _newest(same)
        if latest is None or not _is_publish_approval(latest):
            declined = latest or same[0]
            said = str(declined.get("close_reason") or "").strip()
            return (
                f"gate {declined['id']} for this very content was closed with {said!r}, which "
                "is not an approval — bh does not ask again for the same content. Edit the "
                f"bead, or `bd -C {cwd} reopen {declined['id']}` to reconsider."
            )
        later = _later_marked([g for g in gates if g not in own], latest)
        if later:
            ids = ", ".join(str(g.get("id")) for g in later)
            notes.append(
                f"a later gate ({ids}) says {PUBLISH_GATE_MARKER} in other words than bh's, so "
                f"gate {latest['id']} does not decide — read it first."
            )
        if decider is latest and not later:
            if refusal := _approver_refusal(cwd, latest, actor):
                return refusal
            if _shown(cwd, latest["id"]) != [payload.comment()]:
                return (
                    f"gate {latest['id']} was approved without showing this content — "
                    f"`bd -C {cwd} reopen {latest['id']}` and run publish again."
                )
            held = ", ".join(str(g.get("id")) for g in gates if _is_open(g))
            if held:
                return f"{bead} has open gates ({held}) — nothing is published while one is open."
            return ""

    if decider and _gate_digest(decider, bead) != payload.digest:
        notes.append(_stale_line(cwd, decider, bead, payload))
    before = "".join(f"{note}\n  " for note in notes)
    res = bd_cli.routes(cwd).gate_create(
        bead,
        _PUBLISH_GATE_TYPE,
        _publish_gate_reason(bead, payload.digest),
        actor=actor,
        capture=True,
    )
    if res.returncode:
        return f"could not open a publication gate: {bd.err_line(res)}"
    opened = [
        g
        for g in _bead_gates(bead, cwd) or []
        if _is_open(g) and _gate_digest(g, bead) == payload.digest
    ]
    if not opened:
        return f"a publication gate was opened for {bead} but could not be read back"
    gate_id = opened[0]["id"]
    return _show_on(cwd, gate_id, payload, warnings, actor) or _waiting(
        cwd,
        bead,
        gate_id,
        f"{before}Opened publication gate {gate_id} for {bead}.",
        payload,
        warnings,
    )


# -- the send: at most one create (bh-09jscw) -------------------------------------------------
# ``publication`` on the bead says how far a send got. "sending" is written before the call, so a
# process that dies anywhere after it leaves a bead bh will not send again.

_PUBLICATION_KEY = "publication"
_SENDING, _SENT = "sending", "sent"


def _state_engine():
    from . import engine

    return engine.get_engine(config.load())


def _pull_only(cwd) -> bool:
    """The contribution policy `bh hive sync` obeys: a pull-only hive is never pushed."""
    from . import sync_policy

    try:
        entry = registry.entry_for_dir(config.load(), Path(cwd))
    except Exception:  # noqa: BLE001 - an unresolvable directory has no registry policy
        entry = None
    return sync_policy.resolve(entry, Path(cwd)).pull_only


def _pushes_by_itself(cwd) -> bool:
    """The hive's own setting. A push sends ALL its bead state, to a remote that may be public,
    so publish pushes only where that already happens with nobody asking, and never for a
    pull-only hive."""
    from . import state_pusher

    return state_pusher.auto_pushes(config.load(), cwd) and not _pull_only(cwd)


def _hive_name(cwd) -> str:
    try:
        entry = registry.entry_for_dir(config.load(), Path(cwd))
    except Exception:  # noqa: BLE001 - only a name for a command we suggest
        entry = None
    return str((entry or {}).get("prefix") or "<hive>")


#: Dolt's words for a pull from a remote it reached that has no ``main``: there is no shared state
#: yet. bd 1.4 says the first; bd 1.3.4, against a store served by a Dolt server, the second.
_NO_REMOTE_STATE = ("no branches found in remote", 'branch "main" not found on remote')


def _sync_state(cwd, verb: str, actor: str = "", bead: str = "") -> str:
    """Pull the bead state when the store has a remote, and push it where the hive pushes by
    itself; why it failed, or ``""``."""
    if verb == "push" and not _pushes_by_itself(cwd):
        return ""
    engine = _state_engine()
    listing = engine.list_remotes(cwd)
    if not listing.ok:
        return f"the store's state remotes could not be read ({listing.error})"
    if not listing.remotes:
        return ""
    if verb == "pull":
        res = engine.pull_state(cwd)
    else:
        res = engine.push_state(cwd, actor=actor, message=f"contrib publish {bead}")
    if res.returncode == 0:
        return ""
    if verb == "pull":
        said = f"{res.stdout or ''} {res.stderr or ''}"
        if any(words in said for words in _NO_REMOTE_STATE):
            return ""
    return f"the state {verb} failed: {bd.err_line(res) or f'exit {res.returncode}'}"


def _token_source(cfg):
    """The credential chain the intake outbox uses (``plugins.tracker-github.credential``)."""
    from . import run
    from .intake_services import _credential_source_names

    return run.github_token_source(names=_credential_source_names(cfg))


def _github_transport():
    """The ``httpx`` transport to GitHub; None is the network. Tests put a fake here."""
    return None


@contextmanager
def _publication_lock(cwd, bead: str):
    """One send of a bead at a time on this host."""
    path = config.cache_dir() / "publish" / f"{_sha([str(cwd), bead])[:24]}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _publication(data: dict) -> dict:
    found = (data.get("metadata") or {}).get(_PUBLICATION_KEY)
    return found if isinstance(found, dict) else {}


def _record(cwd, bead: str, document: dict, actor: str) -> str:
    res = bd_cli.routes(cwd).issue_set_metadata_document(
        bead, _PUBLICATION_KEY, document, actor=actor
    )
    return bd.err_line(res) if res.returncode else ""


def _forget(cwd, bead: str) -> str:
    return f"`bd -C {cwd} update {bead} --unset-metadata {_PUBLICATION_KEY}`"


def _unknown(cwd, bead: str, record: dict) -> str:
    repo, title = record.get("repo", "?"), record.get("title", "?")
    query = quote(f'is:issue in:title "{title}"')
    search = f"https://github.com/{repo}/issues?q={query}"
    return (
        f"a publication of {bead} to {repo} was started and its result is unknown: the issue may "
        "exist. bh will not create one again by itself. Check by hand, in this order.\n"
        f"  1. Search {repo} for the title {title!r}: {search}\n"
        "     (search can lag a few minutes: look at the newest issues too)\n"
        f"  2. If it is there: `bd -C {cwd} update {bead} --external-ref <issue url>`, then "
        f"`bd -C {cwd} set-state {bead} publish=approved --reason published`, then "
        f"{_forget(cwd, bead)}\n"
        f"  3. If it is not there: {_forget(cwd, bead)} and run publish again."
    )


def _finish(cwd, data: dict, url: str, actor: str) -> tuple[int, str, str]:
    """The bookkeeping after an issue exists. Safe to repeat: it creates nothing."""
    bead = str(data.get("id"))
    again = "run publish again to finish; it will not create another issue"
    if data.get("external_ref") != url:
        upd = bd_cli.routes(cwd).issue_set_external_ref(bead, url, actor=actor, capture=True)
        if upd.returncode:
            return 1, f"created {url} but could not record it: {bd.err_line(upd)} — {again}", ""
    flip = bd_cli.routes(cwd).issue_set_state(
        bead,
        _state_arg(PUBLISH_APPROVED),
        reason=f"filed upstream via {config.BINARY_ALIAS} contrib publish",
        actor=actor,
        capture=True,
    )
    if flip.returncode:
        msg = f"created {url} but could not set {PUBLISH_APPROVED}: {bd.err_line(flip)}"
        return 1, f"{msg} — {again}", ""
    return 0, "", f"✓ filed {bead} upstream ({url}) → {PUBLISH_APPROVED}"


def _earlier_send(cwd, data: dict, actor: str) -> tuple[int, str, str] | None:
    """What a record of an earlier send says to do instead of sending, or None for no record."""
    record = _publication(data)
    bead = str(data.get("id"))
    if record.get("state") == _SENT and record.get("url"):
        url = str(record["url"])
        if PUBLISH_APPROVED in (data.get("labels") or []) and data.get("external_ref") == url:
            return 1, f"{bead} is already published: {url}", ""
        return _finish(cwd, data, url, actor)
    if record:
        return 1, _unknown(cwd, bead, record), ""
    return None


def _send(cwd, bead: str, payload: Payload, actor: str) -> tuple[int, str, str]:
    """Create the approved issue, once. Called under the bead's lock."""
    from beadhive_plugins.credentials import scrub

    from .bootstrap import tracker as tracker_root
    from .modules.tracker.contracts import (
        TrackerError,
        TransientFailure,
        WriteOutcomeUnknown,
    )

    if missing := tracker_root.github_create_missing():
        return 1, f"publishing needs `beadhive[github]` installed ({missing} is missing)", ""
    try:
        token = _token_source(config.load())()
    except Exception:  # noqa: BLE001 - its text may hold a credential; never repeated
        token = None
    if token is None:
        return (
            1,
            (
                "no GitHub token: set GITHUB_TOKEN or GH_TOKEN, or log in with `gh auth login` "
                "(plugins.tracker-github.credential.sources says which are read). Nothing was sent."
            ),
            "",
        )
    record = {
        "state": _SENDING,
        "repo": payload.repo,
        "title": payload.title,
        "digest": payload.digest,
    }
    if error := _record(cwd, bead, record, actor):
        return 1, f"could not record the send on {bead}, so nothing was sent: {error}", ""
    if error := _sync_state(cwd, "push", actor, bead):
        undone = bd_cli.routes(cwd).issue_unset_metadata(bead, [_PUBLICATION_KEY], actor=actor)
        kept = f"; clear {_forget(cwd, bead)}" if undone.returncode else ""
        return 1, f"nothing was sent: {error} — run publish again{kept}", ""
    try:
        url = tracker_root.create_github_issue(
            token_source=lambda: token,
            repo=payload.repo,
            title=payload.title,
            body=payload.body,
            labels=payload.labels,
            transport=_github_transport(),
        )
    except Exception as exc:  # noqa: BLE001 - anything unproven leaves the record in place
        said = scrub(f"{type(exc).__name__}: {exc}", [token.value])
        proven = getattr(exc, "nothing_sent", False) or (
            isinstance(exc, TrackerError)
            and not isinstance(exc, WriteOutcomeUnknown | TransientFailure)
        )
        if not proven:
            return 1, f"{said}\n{_unknown(cwd, bead, record)}", ""
        undone = bd_cli.routes(cwd).issue_unset_metadata(bead, [_PUBLICATION_KEY], actor=actor)
        if undone.returncode:
            return (
                1,
                f"nothing was created ({said}); clear {_forget(cwd, bead)}, then run again",
                "",
            )
        if error := _sync_state(cwd, "push", actor, bead):
            said = f"{said} (and {error})"
        return 1, f"nothing was created: {said}", ""
    if error := _record(cwd, bead, {**record, "state": _SENT, "url": url}, actor):
        return (
            1,
            f"created {url} but could not record it: {error}\n{_unknown(cwd, bead, record)}",
            "",
        )
    data = bd.show(bead, cwd) or {"id": bead}
    code, error, message = _finish(cwd, data, url, actor)
    if unshared := _sync_state(cwd, "push", actor, bead):
        note = (
            "the issue is published; only the record of it did not reach the shared bead state "
            f"({unshared}). Pull first with `{config.BINARY_ALIAS} hive sync remotes --pull "
            f"{_hive_name(cwd)}`, after which the hive's automatic push sends it if the host "
            f"daemon is running; `{config.BINARY_ALIAS} doctor` shows while it is unpublished"
        )
        error, message = (error and f"{error}\n{note}"), (message and f"{message}\n⚠ {note}")
    return code, error, message


def publish(cwd, bead, actor, external_ref: str = "") -> tuple[int, str, str]:
    """File ONE curated outbound bead upstream, behind every gate. The contributor's single write.

    Refuses, in order: a non-contributor seat (``guard.publisher_refusal``; the passthrough lets
    nobody push to GitHub, so this is the one door); ``external_ref`` (bh sets it itself); an
    already-published, closed or already-linked bead; content that cannot be shown or holds a
    token; content no human has approved (:func:`publication_refusal`, which opens the approval
    and stops). Only then pulls the state, records and pushes "sending", creates the issue,
    sets the bead's ``external_ref`` for the resolution watch (bh-haak) and flips
    ``outbound:pending`` → ``publish:approved``.
    Returns ``(exit, error, message)``."""
    refusal = guard.publisher_refusal(actor)
    if refusal is not None:
        return 1, refusal, ""
    if external_ref:
        return 1, "--external-ref is not taken: bh creates the issue and sets the reference", ""

    data = bd.show(bead, cwd)
    if data is None:
        return 1, f"{bead} not found", ""
    bead = str(data.get("id") or bead)  # bd resolves a partial id; the gates name the whole one
    if done := _earlier_send(cwd, data, actor):
        return done
    if not is_outbound_candidate(data.get("labels")):
        return (
            1,
            (
                f"{bead} is not an outbound candidate ({OUTBOUND_PENDING} and not "
                f"{PUBLISH_APPROVED}) — nothing to publish"
            ),
            "",
        )

    payload, warnings, refusal = _sendable(cwd, data)
    if payload is None:
        return 1, refusal, ""
    if refusal := publication_refusal(bead, cwd, payload, warnings, actor):
        return 1, refusal, ""

    with _publication_lock(cwd, bead):
        # Another host's send, edit or withdrawn approval arrives here, before the last reads.
        if error := _sync_state(cwd, "pull"):
            return 1, f"nothing was sent: {error}", ""
        # Read last: the bead and target again, and they must still be what was approved.
        latest = bd.show(bead, cwd)
        if latest is not None and (done := _earlier_send(cwd, latest, actor)):
            return done
        final = _sendable(cwd, latest)[0] if latest is not None else None
        if final is None or final.digest != payload.digest:
            message = f"{bead} changed while it was being published — nothing was sent; run again"
            return 1, message, ""
        if refusal := publication_refusal(bead, cwd, payload, warnings, actor):
            return 1, refusal, ""
        return _send(cwd, bead, payload, actor)


def _state_arg(label: str) -> str:
    """A ``<dim>:<value>`` label-cache constant → the ``<dim>=<value>`` arg ``bd set-state`` takes
    (keeps the state vocabulary single-owned in ``state.py``)."""
    return label.replace(":", "=", 1)
