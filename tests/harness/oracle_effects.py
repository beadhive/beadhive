"""First-party effect dumpers for the replay oracle (bh-4bq1ed).

rust-anything saw only stdout and the cwd; bh's real side effects live elsewhere: bead state in
Dolt, git refs and worktree config outside the cwd, layered config files, and HTTP behind a
service client (docs/spikes/bh-y2pzwq-rust-anything-evaluation.md). ADR Decision 9 rule 1 makes
those effects part of recorded behaviour, so ``oracle_cases.record_case(effects_dumper=...)`` takes
a dumper built here and ``replay_case`` compares it, failing when a port prints the right stdout
and skips the effect.

A dumper is a ``Dumper``: a zero-argument callable returning TEXT, plus a REQUIRED
``loosenings``, a ``{name: fingerprint}`` map of everything it throws away or rewrites (ADR
Decision 9 rule 3: loosening is never invisible; ``{}`` says "nothing"), plus an optional
``before_run`` hook that ``record_case`` / ``replay_case`` call after fixture setup and before
every run. ``record_case`` stores the map in the case entry (covered by the
digest), ``replay_case`` prints the names on the first line of the verdict and refuses a dumper
whose map differs from the recorded one. A plain callable with no ``loosenings`` is never read as
"loosens nothing": ``oracle_cases.dumper_loosenings`` records it as
``effects:undeclared:effects_dumper``, and ``compose`` records a plain section as
``effects:undeclared:<section>``. The declared loosenings are:

* ``effects:normalizer:<name>``  an ``oracle_normalizers`` rewrite (with its fingerprint);
* ``effects:scrub:<label>``      a fixture root (a World's tmp dir ...) replaced by a label;
* ``effects:volatile-keys:top-level``  ``VOLATILE_KEYS`` dropped from the TOP LEVEL of each bead,
  gate and comment row only (clock readings, content revisions); the same key nested anywhere
  else, such as ``metadata.revision``, is kept;
* ``effects:comment-ids``       the per-comment UUID dropped (comments still compare in order);
* ``effects:dependency-edges``  a bead's ``dependencies`` and ``dependents`` compared as
  ``[from, type, to]`` edges (the rest of each row is bd's copy of the other bead);
* ``effects:drop_keys=<keys>`` / ``effects:skip_paths=<paths>``  request-log body keys (at any
  depth) and request paths the caller removed;
* ``effects:alias-ids``          bead and gate ids MINTED DURING THE RUN replaced by ordinals
  (``bead-N`` / ``gate-N``); ids that existed when the dumper was built stay raw;
* ``effects:fixture-id:<label>``  a pre-existing bead id the caller pinned to a label;
* ``effects:alias-oids``         git object names replaced by ordinals (``commit-N`` ...);
* ``effects:git-config-denylist``  the platform-dependent git keys left out (all else is kept);
* ``effects:git-config-volatile:<key>``  a git-config key that must exist but whose value is
  masked (a per-run claim incarnation);
* ``effects:yaml-parsed``        config layers compared as parsed data (ruamel, YAML 1.2, as bh
  parses them), not bytes: comments, key order and quoting style are not effects, types are.

Every dumper is deterministic and read-only. An unreadable fixture (a failing ``git`` or ``bd``
read) raises ``OracleError``; it never dumps as empty. Only the fixture is read: a
``harness.world.World`` (hermetic env, isolated shared Dolt server), a ``harness.hive.Hive`` and
the in-process ``FakeHqService`` / ``FakeBeadsService`` request logs. Nothing here builds a
fixture, opens the network or touches a live hive.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from harness import beads
from harness import oracle_normalizers as norms
from harness.oracle_cases import dumper_loosenings
from harness.oracle_errors import OracleError

__all__ = [
    "ABSENT",
    "BEAD_NORMALIZERS",
    "FIXTURE_KEY_SEED",
    "GIT_CONFIG_DENYLIST",
    "GIT_CONFIG_VOLATILE",
    "VOLATILE_KEYS",
    "Dumper",
    "beads_dump",
    "canonical",
    "compose",
    "config_layers_dump",
    "fixture_public_key",
    "git_dump",
    "signed_request_log",
    "verify_request_log",
    "world_config_layers",
]

#: What a layer that does not exist dumps as (a tag no parsed document can produce), so "the port
#: never wrote the file" is a difference.
ABSENT: Mapping[str, Any] = {"!absent": True}

#: Normalizers the bead and config dumpers apply unless told otherwise. By name; each one is a
#: declared loosening. Git and request-log dumpers apply none by default.
BEAD_NORMALIZERS: tuple[str, ...] = ("timestamp", "revision-hash")

#: Keys dropped from the TOP LEVEL of a bead, gate or comment row: clock readings and content
#: revisions that differ per run. Declared as ``effects:volatile-keys:top-level``; nested
#: occurrences are kept. Request logs never drop these (a ``revision`` there is a CAS value).
VOLATILE_KEYS = frozenset(
    {
        "created_at",
        "updated_at",
        "closed_at",
        "deleted_at",
        "resolved_at",
        "started_at",
        "last_activity",
        "revision",
        "dolt_commit",
        "commit_hash",
        "content_hash",
    }
)
VOLATILE_LOOSENING = "effects:volatile-keys:top-level"

#: A comment row's ``id`` is a UUID minted per comment; it is dropped (declared
#: ``effects:comment-ids``) and comments are compared in bd's order by every other field.
COMMENT_ID_LOOSENING = "effects:comment-ids"

#: Dependency and dependent rows are compared as ``[from, type, to]`` edges only.
DEPENDENCY_EDGE_LOOSENING = "effects:dependency-edges"

#: Top-level bead keys re-rendered by ``_bead_view``: labels sorted, comments as rows, and
#: ``dependencies`` / ``dependents`` as ``[from, type, to]`` edges (declared
#: ``effects:dependency-edges``: the rest of a dependency row is bd's copy of the other bead).
#: Top level ONLY: a nested key of the same name (``metadata.labels``) is an ordinary value.
STRUCTURAL_KEYS = frozenset({"comments", "dependencies", "dependents", "labels"})

#: The derived lease length (``lease_expires_at`` minus ``heartbeat_at``, in seconds), added to a
#: bead row that has both: the timestamps themselves are normalized, the claim TTL is behaviour.
LEASE_SECONDS_KEY = "derived:lease_seconds"

#: ``git config`` keys left out of the worktree config dump because they differ by platform, not
#: by behaviour. Every other key of the global, local and worktree scopes is dumped.
GIT_CONFIG_DENYLIST: tuple[str, ...] = (
    "core.filemode",
    "core.ignorecase",
    "core.logallrefupdates",
    "core.precomposeunicode",
    "core.symlinks",
)

#: git-config keys that must EXIST but whose VALUE is minted per run (a random claim incarnation).
#: The key stays in the dump with its value masked; each is a declared loosening.
GIT_CONFIG_VOLATILE: tuple[str, ...] = ("beadhive.claimincarnation",)

#: A FIXTURE key, never a real one: the 32-byte seed is public so any run reproduces the same
#: Ed25519 signature (RFC 8032 signatures are deterministic).
FIXTURE_KEY_SEED = bytes(range(32))


def _fp(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class Dumper:
    """An effects dumper: call it for the text; ``loosenings`` names what it loosens.

    ``loosenings`` is REQUIRED: a dumper that loosens nothing says so with ``{}``, so wrapping a
    callable never silently drops what it rewrites. ``before_run`` (optional) is called after
    fixture setup and before the command runs; ``oracle_cases.record_case`` and ``replay_case``
    call it before every run, and a caller dumping by hand calls it at the same moment.
    """

    fn: Callable[[], str]
    loosenings: Mapping[str, str]
    before_run: Callable[[], None] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.loosenings, Mapping) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in self.loosenings.items()
        ):
            raise OracleError("Dumper.loosenings must map names to fingerprints ({} for none)")

    def __call__(self) -> str:
        return self.fn()


def _norm_loosenings(names: Iterable[str]) -> dict[str, str]:
    names = list(names)
    norms.resolve(names)
    return {f"effects:normalizer:{n}": norms.fingerprints([n])[n] for n in names}


def _scrub_loosenings(scrub: Mapping[str, str] | None) -> dict[str, str]:
    return {f"effects:scrub:{label}": _fp("scrub", label) for label in (scrub or {}).values()}


def _finish(text: str, normalize: Sequence[str], scrub: Mapping[str, str] | None) -> str:
    # Longest literal first so a root is not half-eaten by a shorter parent of it.
    for literal, label in sorted((scrub or {}).items(), key=lambda kv: -len(kv[0])):
        if literal:
            text = text.replace(literal, label)
    return norms.apply(norms.resolve(normalize), text)


def canonical(value: Any) -> str:
    """Stable JSON: sorted keys, two-space indent, trailing newline.

    JSON types only. Nothing is stringified behind the caller's back (a date and the string of a
    date would dump alike), so a value with no JSON form raises ``OracleError``.
    """
    try:
        return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    except (TypeError, ValueError) as exc:
        raise OracleError(f"effects dump has a value with no JSON form: {exc}") from exc


def _drop_top(row: Mapping[str, Any], drop: Iterable[str]) -> dict[str, Any]:
    """``row`` without the keys in ``drop``, at the TOP LEVEL only."""
    gone = frozenset(drop)
    return {k: v for k, v in row.items() if k not in gone}


def _strip(value: Any, drop: frozenset[str]) -> Any:
    """``value`` without the keys in ``drop`` at ANY depth (request-log ``drop_keys`` only)."""
    if isinstance(value, dict):
        return {k: _strip(v, drop) for k, v in sorted(value.items()) if k not in drop}
    if isinstance(value, list):
        return [_strip(v, drop) for v in value]
    return value


def compose(**sections: Callable[[], str]) -> Dumper:
    """One effects dumper out of named sections, e.g. ``compose(beads=..., git=...)``.

    The sections render under ``== name ==`` headers in name order, so adding a section later is a
    visible difference. Each section's ``before_run`` hook runs from the composed one. The
    loosenings of all sections are merged (a plain callable is ``effects:undeclared:<section>``);
    two sections declaring the same name with different fingerprints raise ``OracleError``.
    """
    merged: dict[str, str] = {}
    for name, section in sections.items():
        for key, fingerprint in dumper_loosenings(section, name).items():
            if merged.setdefault(key, fingerprint) != fingerprint:
                raise OracleError(f"sections declare different {key!r} loosenings")
    hooks = [h for s in sections.values() if (h := getattr(s, "before_run", None)) is not None]

    def dump() -> str:
        return "".join(f"== {name} ==\n{sections[name]()}" for name in sorted(sections))

    def before_run() -> None:
        for hook in hooks:
            hook()

    return Dumper(dump, merged, before_run if hooks else None)


# --- beads -------------------------------------------------------------------------------------


def _bd_reader(repo: Path) -> Callable[..., Any]:
    def read(*args: str) -> Any:
        # ``bd ... --json`` prints ``null`` for an empty list; a failed bd or unparseable output is
        # an unreadable fixture (None), never an empty one.
        done = beads.bd(*args, "--json", cwd=repo, check=False, capture=True)
        if done.returncode != 0:
            return None
        text = (done.stdout or "").strip()
        if text in ("", "null"):
            return []
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    return read


def _as_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        for key in ("issues", "items", "gates"):
            if isinstance(value.get(key), list):
                return value[key]
        return [value]
    return [row for row in value or [] if isinstance(row, dict)]


def _read(reader: Callable[..., Any], *args: str) -> list[dict[str, Any]]:
    """One ``bd`` read as rows. ``None`` means bd failed or printed nothing parseable: refuse."""
    value = reader(*args)
    if value is None:
        raise OracleError(f"bd {' '.join(args)}: unreadable fixture (no JSON from bd)")
    return _as_list(value)


def _store_ids(reader: Callable[..., Any]) -> set[str]:
    """Every bead and gate id in the store now."""
    rows = _read(reader, "list", "--all", "--limit", "0") + _read(reader, "gate", "list", "--all")
    return {str(row["id"]) for row in rows if "id" in row}


#: ``bd show`` flag that adds each bead's comments to its JSON row.
INCLUDE_COMMENTS = "--include-comments"


def _show_all(reader: Callable[..., Any], ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Every bead's ``bd show`` row WITH its comments (``comments``), from ONE bd process for the
    whole store (bh-pxwg1m), not two per bead: ``bd show ID... --include-comments``.

    Each row is the one a one-id ``bd show ID`` gives plus the ``comments`` a ``bd comments ID``
    lists, in the same order (checked on bd 1.3.4 and 1.4.0 against the fixture templates); the
    one key the flag changes is put back: without the flag bd sets ``comments_omitted: true`` on a
    bead that has comments, and with it bd lists them instead. bd leaves the field out for a bead
    without comments, so a bead whose ``comment_count`` is not 0 that came back with no comments
    is refused, never dumped as having none. Nothing else is derived: every other key is bd's."""
    if not ids:
        return {}
    shown: dict[str, dict[str, Any]] = {}
    for row in _read(reader, "show", *ids, INCLUDE_COMMENTS):
        bead = str(row.get("id"))
        if bead not in ids or bead in shown:
            raise OracleError(f"bd show {INCLUDE_COMMENTS}: unexpected or repeated row {bead!r}")
        listed = row.get("comments")
        plain = {k: v for k, v in row.items() if k != "comments"}
        if listed:
            plain["comments_omitted"] = True
        elif row.get("comment_count"):
            raise OracleError(
                f"bd show {INCLUDE_COMMENTS}: {bead} has comment_count "
                f"{row['comment_count']} but no comments"
            )
        plain["comments"] = _as_list(listed)
        shown[bead] = plain
    missing = [bead for bead in ids if bead not in shown]
    if missing:
        raise OracleError(f"bd show {INCLUDE_COMMENTS}: no row for {missing}")
    return shown


def _dep_edge(owner: str, dep: Mapping[str, Any]) -> list[str]:
    source = dep.get("issue_id") or owner
    target = dep.get("depends_on_id") or dep.get("id") or ""
    return [str(source), str(dep.get("type") or dep.get("dependency_type") or ""), str(target)]


def _dependent_edge(owner: str, dep: Mapping[str, Any]) -> list[str]:
    source = dep.get("issue_id") or dep.get("id") or ""
    target = dep.get("depends_on_id") or owner
    return [str(source), str(dep.get("type") or dep.get("dependency_type") or ""), str(target)]


def _seconds(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _bead_view(shown: dict[str, Any]) -> dict[str, Any]:
    comments = [_drop_top(c, VOLATILE_KEYS | {"id"}) for c in shown.get("comments") or []]
    deps = [_dep_edge(shown["id"], d) for d in shown.get("dependencies") or []]
    kept = _drop_top(shown, VOLATILE_KEYS | STRUCTURAL_KEYS)
    kept["labels"] = sorted(shown.get("labels") or [])
    kept["dependencies"] = sorted(deps)
    kept["dependents"] = sorted(
        _dependent_edge(shown["id"], d) for d in shown.get("dependents") or []
    )
    kept["comments"] = comments
    start, end = _seconds(shown.get("heartbeat_at")), _seconds(shown.get("lease_expires_at"))
    if start is not None and end is not None:
        kept[LEASE_SECONDS_KEY] = round(end - start)
    return kept


ID_ALIAS_VERSION = "4"
_CHILD_ID = re.compile(r"^(.+)(\.\d+)$")
#: Labels a caller may not pin an id to: they are the shape of an alias this module mints.
_ALIAS_SHAPE = re.compile(r"^(?:bead|gate)-\d+(?:\.\d+)*$")


def _walk(value: Any, rename: Callable[[str], str]) -> Any:
    """``value`` with ``rename`` applied to every string and every mapping key."""
    if isinstance(value, dict):
        return {rename(k): _walk(v, rename) for k, v in value.items()}
    if isinstance(value, list):
        return [_walk(v, rename) for v in value]
    if isinstance(value, str):
        return rename(value)
    return value


def _settle(kind: str, view: dict[str, Any]) -> dict[str, Any]:
    """Re-sort the set-like lists of a renamed bead (their order followed the raw ids)."""
    if kind == "bead":
        view["labels"] = sorted(view.get("labels") or [])
        view["dependencies"] = sorted(view.get("dependencies") or [])
        view["dependents"] = sorted(view.get("dependents") or [])
    return view


class _Aliaser:
    """Rename the ids of one bead report (see ``_alias_ids``)."""

    def __init__(
        self, report: dict[str, Any], fixed: Mapping[str, str], preexisting: set[str]
    ) -> None:
        self.entities: dict[str, tuple[str, Any]] = {
            k: ("bead", v) for k, v in report["beads"].items()
        }
        for gate in report["gates"]:
            if str(gate.get("id")) in self.entities:
                raise OracleError(f"id {gate.get('id')} is listed twice (bead and gate, or gates)")
            self.entities[str(gate.get("id"))] = ("gate", gate)
        self.fixed = fixed
        everything = set(self.entities)
        self.parent = {}
        for raw in everything:
            m = _CHILD_ID.match(raw)
            if m and m.group(1) in everything:
                self.parent[raw] = m.group(1)
        self.minted = {
            raw
            for raw in everything
            if raw not in preexisting and raw not in fixed and raw not in self.parent
        }
        self.referrers: dict[str, set[str]] | None = None
        names = sorted(everything | set(fixed), key=len, reverse=True)
        self.pattern = (
            re.compile(rf"(?<![\w-])(?:{'|'.join(re.escape(n) for n in names)})(?![\w-])")
            if names
            else None
        )

    def root(self, raw: str) -> str:
        while raw in self.parent and raw not in self.fixed:
            raw = self.parent[raw]
        return raw

    def name(self, raw: str, base: Callable[[str], str]) -> str:
        """Pinned -> label; a child -> its parent's name plus its suffix; minted -> ``base``;
        anything else (pre-existing, or not in the store) stays raw."""
        if raw in self.fixed:
            return self.fixed[raw]
        if raw in self.parent:
            return self.name(self.parent[raw], base) + raw[len(self.parent[raw]) :]
        if raw in self.minted:
            return base(raw)
        return raw

    def render(self, raw: str, base: Callable[[str], str]) -> Any:
        kind, view = self.entities[raw]
        return _settle(kind, self.rename(view, base))

    def rename(self, value: Any, base: Callable[[str], str]) -> Any:
        if self.pattern is None:
            return value
        pattern = self.pattern
        return _walk(value, lambda s: pattern.sub(lambda m: self.name(m.group(0), base), s))

    def seen(self, raw: str, mark: str, as_: str, colour: Mapping[str, int]) -> str:
        """``raw``'s content with the minted id ``mark`` as ``as_`` and every other minted id as
        its colour: no raw minted id is left in it."""
        view = self.render(raw, lambda o: as_ if o == mark else f"<{colour[o]}>")
        return json.dumps(view, sort_keys=True)

    def refine(self, start: Mapping[str, int] | None = None) -> dict[str, int]:
        """Colour refinement over the minted ids from ``start`` (all equal by default) until the
        partition stops splitting (see ``_alias_ids``): id-free colours."""
        if self.referrers is None:
            self.referrers = {m: set() for m in self.minted}
            for raw in self.entities:
                for target in self.mentions(raw):
                    self.referrers[target].add(raw)
        referrers = self.referrers
        colour = dict(start) if start is not None else {m: 0 for m in self.minted}
        splits = len(set(colour.values()))
        while self.minted:
            signature = {
                m: json.dumps(
                    [
                        self.entities[m][0],
                        colour[m],
                        self.seen(m, m, "<SELF>", colour),
                        sorted(self.seen(r, m, "<TARGET>", colour) for r in referrers[m]),
                    ]
                )
                for m in self.minted
            }
            ranks = {s: i for i, s in enumerate(sorted(set(signature.values())))}
            colour = {m: ranks[signature[m]] for m in self.minted}
            if len(ranks) == splits:
                break
            splits = len(ranks)
        return colour

    def mentions(self, raw: str) -> set[str]:
        """The minted roots ``raw``'s entity names (through a child id too), itself excluded."""
        if self.pattern is None:
            return set()
        text = json.dumps(self.entities[raw][1])
        found = {self.root(m.group(0)) for m in self.pattern.finditer(text)}
        return {r for r in found if r in self.minted and r != raw}


#: How many individualisations ``_alias_ids`` may try before it gives up on a symmetric report.
ALIAS_SEARCH_BUDGET = 5000


def _alias_ids(
    report: dict[str, Any], fixed: Mapping[str, str], preexisting: set[str]
) -> dict[str, Any]:
    """Rewrite the ids MINTED DURING THE RUN to ``bead-N`` / ``gate-N``; pinned ids to labels.

    ``preexisting`` is every id the store held in the snapshot: those stay RAW (a run that acts on
    the wrong existing bead shows), unless pinned in ``fixed``. A hierarchical child
    (``<parent>.<n>``) keeps its suffix and follows its parent's name.

    Ordinals do not depend on the random ids (individualisation-refinement, as in canonical graph
    labelling). The minted entities are partitioned by colour refinement: an entity's colour
    starts equal for all, and each round becomes the rank of its id-free signature, its own content
    (itself as ``<SELF>``, every other minted id as its current colour, a pinned id as its label, a
    raw id as itself) plus how every entity that names it sees it (that entity's content with this
    one as ``<TARGET>``). Rounds repeat until the partition stops splitting; ordinals follow the
    colour. Entities still tied are interchangeable when swapping any two of their aliases leaves
    the dump unchanged; then the order among them cannot show. Otherwise the first such tie (by
    colour) is broken by trying EACH member as the distinct one, refining again, and keeping the
    smallest dump, which no raw id can change. A report so symmetric that this takes more than
    ``ALIAS_SEARCH_BUDGET`` tries raises ``OracleError``.
    """
    a = _Aliaser(report, fixed, preexisting)

    def assign(colour: Mapping[str, int]) -> dict[str, str]:
        alias: dict[str, str] = {}
        for kind in ("bead", "gate"):
            ordered = sorted(
                (m for m in a.minted if a.entities[m][0] == kind), key=lambda m: (colour[m], m)
            )
            alias.update({raw: f"{kind}-{n}" for n, raw in enumerate(ordered, start=1)})
        return alias

    def build(names: Mapping[str, str]) -> dict[str, Any]:
        base = names.__getitem__
        out: dict[str, Any] = {"beads": {}, "gates": []}
        for raw, (kind, _view) in a.entities.items():
            view = a.render(raw, base)
            if kind == "bead":
                out["beads"][a.name(raw, base)] = view
            else:
                out["gates"].append(view)
        out["gates"].sort(key=lambda g: str(g.get("id")))
        return out

    def asymmetric_tie(colour: Mapping[str, int], alias: Mapping[str, str], text: str) -> list[str]:
        """The first tie (by colour) whose order can show in the dump, or ``[]``."""
        ties: dict[int, list[str]] = {}
        for m in a.minted:
            ties.setdefault(colour[m], []).append(m)
        for c in sorted(ties):
            tied = sorted(ties[c])
            # Adjacent swaps generate every order of the tie, so if none of them shows, none does.
            for x, y in zip(tied, tied[1:], strict=False):
                if canonical(build({**alias, x: alias[y], y: alias[x]})) != text:
                    return tied
        return []

    tries = 0

    def search(colour: dict[str, int]) -> tuple[str, dict[str, Any]]:
        nonlocal tries
        alias = assign(colour)
        out = build(alias)
        text = canonical(out)
        tied = asymmetric_tie(colour, alias, text)
        if not tied:
            return text, out
        best: tuple[str, dict[str, Any]] | None = None
        for x in tied:
            tries += 1
            if tries > ALIAS_SEARCH_BUDGET:
                raise OracleError(
                    f"beads_dump: the minted entities are too symmetric to order within "
                    f"{ALIAS_SEARCH_BUDGET} tries; use alias_ids=False or make the entities "
                    "distinguishable"
                )
            mine = colour[x]
            split = {m: 2 * c + (1 if c == mine and m != x else 0) for m, c in colour.items()}
            found = search(a.refine(split))
            if best is None or found[0] < best[0]:
                best = found
        assert best is not None
        return best

    return search(a.refine())[1]


#: Labels that would read as a refinement token (``<3>``, ``<SELF>``, ``<TARGET>``).
_TOKEN_SHAPE = re.compile(r"^<(?:\d+|SELF|TARGET)>$")


def _check_labels(fixed: Mapping[str, str]) -> None:
    """The ``fixed_ids`` checks that need no store: labels are non-empty strings, unique, and not
    the shape of an alias (``bead-3``) or of a refinement token (``<3>``)."""
    labels = list(fixed.values())
    for raw, label in fixed.items():
        if not isinstance(label, str) or not label.strip():
            raise OracleError(f"fixed_ids: {raw!r} needs a non-empty string label")
        if _ALIAS_SHAPE.match(label):
            raise OracleError(f"fixed_ids: label {label!r} has the shape of a minted alias")
        if _TOKEN_SHAPE.match(label):
            raise OracleError(f"fixed_ids: label {label!r} has the shape of a refinement token")
        if labels.count(label) > 1:
            raise OracleError(f"fixed_ids: label {label!r} is given to more than one id")


def _check_pinned(fixed: Mapping[str, str], ids: set[str], *, before: bool) -> None:
    """The ``fixed_ids`` checks against the store's ``ids``: no label is itself an id, and (in
    the snapshot ``before`` the run) every pinned id exists."""
    for raw, label in fixed.items():
        if label in ids or label in fixed:
            raise OracleError(f"fixed_ids: label {label!r} is itself a bead id")
        if before and raw not in ids:
            raise OracleError(
                f"fixed_ids: {raw!r} is not in the store; only an id that exists before the run "
                "can be pinned"
            )


def beads_dump(
    repo: Path,
    *,
    read: Callable[..., Any] | None = None,
    normalize: Sequence[str] = BEAD_NORMALIZERS,
    scrub: Mapping[str, str] | None = None,
    alias_ids: bool = True,
    fixed_ids: Mapping[str, str] | None = None,
) -> Dumper:
    """Dump every bead of ``repo``'s store: fields, labels, dependency edges, comments and gates.

    ``read(*bd_args)`` returns parsed ``bd <bd_args> --json`` output; the default runs the real
    ``bd`` in ``repo`` (the World's isolated store) and returns ``None`` when bd fails or prints
    no JSON, and ``[]`` for bd's ``null``. ``None`` raises ``OracleError``. Beads are keyed by id,
    edges sorted by (from, type, to), comments in bd's own order (it is the history), gates by
    id. ``VOLATILE_KEYS`` are dropped from the top level of each bead, gate and comment row;
    ``labels`` / ``dependencies`` / ``comments`` / ``dependents`` are re-rendered at the top level
    only (dependencies and dependents as edges). A bead with both ``heartbeat_at`` and
    ``lease_expires_at`` also gets ``derived:lease_seconds``.

    With ``alias_ids`` (default) the dumper's ``before_run`` hook takes a SNAPSHOT of the store's
    ids, after fixture setup and before the run: ``record_case`` and ``replay_case`` call it before
    every run, and a caller dumping by hand must call it at that moment, or the dump raises
    ``OracleError``. The snapshot ids are pre-existing and stay raw, except the ones named in
    ``fixed_ids`` (``{id: label}``), which are pinned to their label. Every id minted later becomes
    ``bead-N`` / ``gate-N`` (see ``_alias_ids``). A pinned id must be in the snapshot, and a label
    must be unique, non-empty, never an id of the store, and not the shape of an alias (``bead-3``)
    or a refinement token (``<3>``). Turn aliasing off for a fixed-id template.
    Loosenings: the volatile keys, the aliasing (and each pinned id), normalizers, scrub labels.
    """
    reader = read or _bd_reader(repo)
    fixed = dict(fixed_ids or {})
    if fixed and not alias_ids:
        raise OracleError("fixed_ids needs alias_ids")
    _check_labels(fixed)
    snapshot: dict[str, set[str]] = {}

    def before_run() -> None:
        ids = _store_ids(reader)
        _check_pinned(fixed, ids, before=True)
        snapshot["ids"] = ids

    def dump() -> str:
        if alias_ids and "ids" not in snapshot:
            raise OracleError(
                "beads_dump: no id snapshot; call before_run() after fixture setup and before the "
                "run (record_case and replay_case do it before every run)"
            )
        out: dict[str, Any] = {"beads": {}, "gates": []}
        rows = sorted(_read(reader, "list", "--all", "--limit", "0"), key=lambda r: r["id"])
        shown = _show_all(reader, [str(row["id"]) for row in rows])
        for row in rows:
            full = {**row, **shown[str(row["id"])]}
            out["beads"][full["id"]] = _bead_view(full)
        out["gates"] = [_drop_top(g, VOLATILE_KEYS) for g in _read(reader, "gate", "list", "--all")]
        if alias_ids:
            _check_pinned(
                fixed, set(out["beads"]) | {str(g.get("id")) for g in out["gates"]}, before=False
            )
            out = _alias_ids(out, fixed, snapshot["ids"])
        else:
            out["gates"].sort(key=lambda g: str(g.get("id")))
        return _finish(canonical(out), normalize, scrub)

    declared = {
        VOLATILE_LOOSENING: _fp("volatile", "top-level", *sorted(VOLATILE_KEYS)),
        COMMENT_ID_LOOSENING: _fp("comment-ids", "1"),
        DEPENDENCY_EDGE_LOOSENING: _fp("dependency-edges", "from", "type", "to"),
        **_norm_loosenings(normalize),
        **_scrub_loosenings(scrub),
    }
    if not alias_ids:
        return Dumper(dump, declared)
    declared["effects:alias-ids"] = _fp("alias-ids", ID_ALIAS_VERSION)
    for label in fixed.values():
        declared[f"effects:fixture-id:{label}"] = _fp("fixture-id", label)
    return Dumper(dump, declared, before_run)


# --- git ---------------------------------------------------------------------------------------


def _git(
    repo: Path, *args: str, ok: Iterable[int] = (0,), env: Mapping[str, str] | None = None
) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env=None if env is None else dict(env),
    )
    if done.returncode not in tuple(ok):
        raise OracleError(
            f"git {' '.join(args)} in {repo}: exit {done.returncode}: {done.stderr.strip()}"
        )
    return done.stdout


def _worktree_blocks(repo: Path, env: Mapping[str, str] | None = None) -> list[dict[str, str]]:
    """``git worktree list --porcelain`` as one dict per worktree (``locked``/``prunable`` carry
    their reason, possibly empty, and are absent when not set)."""
    blocks: list[dict[str, str]] = []
    for line in _git(repo, "worktree", "list", "--porcelain", env=env).splitlines():
        if not line:
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            blocks.append({"path": value})
        elif blocks:
            blocks[-1][key] = value
    return sorted(blocks, key=lambda b: b["path"])


def _identity_config(
    worktree: Path, volatile: Sequence[str], env: Mapping[str, str] | None = None
) -> list[list[str]]:
    """Every key of the global, local and worktree git-config scopes except the deny-list; the
    value of a ``volatile`` key is masked to ``<VOLATILE>`` (the key still has to be there)."""
    entries: list[list[str]] = []
    for line in _git(worktree, "config", "--list", "--show-scope", env=env).splitlines():
        scope, _, kv = line.partition("\t")
        key, _, value = kv.partition("=")
        if scope in {"global", "local", "worktree"} and key.lower() not in GIT_CONFIG_DENYLIST:
            masked = "<VOLATILE>" if key.lower() in volatile else value
            entries.append([scope, key, masked])
    return sorted(entries)


def git_dump(
    repo: Path,
    *,
    integration: str = "refs/heads/main",
    normalize: Sequence[str] = (),
    scrub: Mapping[str, str] | None = None,
    volatile_config: Sequence[str] = GIT_CONFIG_VOLATILE,
    env: Mapping[str, str] | None = None,
) -> Dumper:
    """Dump the git state a bh command leaves OUTSIDE its cwd.

    Per ``repo`` (any worktree of the repository): ``integration`` (the ref fork bases are measured
    against), every ref and every worktree. A ref has its name, object type, subject and object
    alias; an annotated tag also has its PEELED alias (``%(*objectname)``). For a commit (or a tag
    peeling to one) it has the alias of its MERGE BASE with ``integration`` (``none`` for unrelated
    history) and ``contains``: the name of every OTHER ref whose tip it contains
    (``for-each-ref --merged``). A worktree has its path, checked-out branch (``detached`` /
    ``bare``) and HEAD alias from ``git worktree list --porcelain``, the same merge base and
    ``contains``, its ``locked`` / ``prunable`` state, and the identity and signing config (every
    global, local and worktree key but ``GIT_CONFIG_DENYLIST``, tagged by scope); a prunable
    worktree, whose directory is gone, has ``identity: null`` and is not read.

    Object names are aliased ``<type>-N`` in first-seen order (refs by name, each followed by its
    peeled object and merge base, then worktree HEADs): two refs on the same commit share an alias
    and two on different commits never do. ``contains`` shows a branch forked from the wrong base
    even after it has commits of its own, whatever the integration branch is: a bead forked off
    ``main`` does not contain its ``wt/bead/epic/*`` container. ``integration`` must resolve to a
    commit, or the dump raises; it is declared as ``effects:git-integration:<ref>``, so a replay
    against another integration ref is refused by name. Paths are not rewritten unless the caller
    passes ``scrub`` (a World's tmp dir), so a worktree at the wrong place shows. A failing git
    read raises ``OracleError``. Loosenings: oid aliasing, the deny-list, the masked
    ``volatile_config`` values, ``scrub`` labels, ``normalize``.

    ``env`` is the environment of every git call (default: the process's own). A case whose dump
    must not depend on the process (a ``GIT_CONFIG_GLOBAL`` a test runner sets, a host's global
    identity) passes the fixture's environment (bh-m53a0u).
    """

    volatile = tuple(k.lower() for k in volatile_config)

    def dump() -> str:
        aliases: dict[str, str] = {}
        counters: dict[str, int] = {}

        def alias(oid: str, kind: str) -> str:
            if oid not in aliases:
                counters[kind] = counters.get(kind, 0) + 1
                aliases[oid] = f"{kind}-{counters[kind]}"
            return aliases[oid]

        base = _git(
            repo, "rev-parse", "--verify", "-q", f"{integration}^{{commit}}", ok=(0, 1), env=env
        )
        if not base.strip():
            raise OracleError(f"git_dump: integration ref {integration!r} is not a commit")

        def ancestry(oid: str, own: str | None) -> dict[str, Any]:
            found = _git(repo, "merge-base", base.strip(), oid, ok=(0, 1), env=env).strip()
            merged = _git(repo, "for-each-ref", f"--merged={oid}", "--format=%(refname)", env=env)
            return {
                "merge_base": alias(found, "commit") if found else "none",
                "contains": sorted(r for r in merged.splitlines() if r and r != own),
            }

        refs = []
        for line in _git(
            repo,
            "for-each-ref",
            "--sort=refname",
            "--format=%(refname)%00%(objecttype)%00%(objectname)%00%(*objecttype)%00"
            "%(*objectname)%00%(contents:subject)",
        ).splitlines():
            name, kind, oid, peeled_kind, peeled, subject = line.split("\0")
            entry: dict[str, Any] = {
                "ref": name,
                "type": kind,
                "oid": alias(oid, kind),
                "peeled": alias(peeled, peeled_kind) if peeled else None,
                "subject": subject,
            }
            commit = oid if kind == "commit" else (peeled if peeled_kind == "commit" else None)
            if commit:
                entry.update(ancestry(commit, name))
            else:
                entry.update({"merge_base": None, "contains": None})
            refs.append(entry)
        trees: list[dict[str, Any]] = []
        for block in _worktree_blocks(repo, env):
            oid = block.get("HEAD")
            prunable = "prunable" in block
            tree: dict[str, Any] = {
                "path": block["path"],
                "head": block.get("branch") or ("bare" if "bare" in block else "detached"),
                "head_oid": alias(oid, "commit") if oid else None,
            }
            tree.update(ancestry(oid, None) if oid else {"merge_base": None, "contains": None})
            tree["locked"] = block.get("locked")
            tree["prunable"] = block.get("prunable")
            tree["identity"] = (
                None if prunable else _identity_config(Path(block["path"]), volatile, env)
            )
            trees.append(tree)
        report = {"integration": integration, "refs": refs, "worktrees": trees}
        return _finish(canonical(report), normalize, scrub)

    declared = {
        "effects:alias-oids": _fp("alias-oids", "3"),
        f"effects:git-integration:{integration}": _fp("git-integration", integration),
        "effects:git-config-denylist": _fp("denylist", *GIT_CONFIG_DENYLIST),
        **{f"effects:git-config-volatile:{k}": _fp("volatile-config", k) for k in volatile},
        **_norm_loosenings(normalize),
        **_scrub_loosenings(scrub),
    }
    return Dumper(dump, declared)


# --- config layers -----------------------------------------------------------------------------


def world_config_layers(world: Any) -> dict[str, Path]:
    """The real config layer files of a ``World``: host ``config.yaml`` (``BH_CONFIG``) and the
    fleet layer at ``config.fleet_path()`` (``<BH_HOME>/hq/fleet.yaml``).

    The fleet path is asked of ``beadhive.config`` in a child process, so it is the path ``bh``
    itself resolves and the harness takes no import dependency on the config module (the config
    consumer ceiling counts importers). The child gets the World's ``BH_HOME`` and ``BH_CONFIG``
    explicitly, whatever the ambient environment says, and a path outside ``world.tmp`` raises
    ``OracleError``: a dumper must never read a live host's config."""
    env = {**os.environ, "BH_HOME": str(world.home), "BH_CONFIG": str(world.cfg_path)}
    done = subprocess.run(
        [sys.executable, "-c", "from beadhive import config; print(config.fleet_path())"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if done.returncode != 0 or not done.stdout.strip():
        raise OracleError(f"cannot resolve the fleet layer path: {done.stderr.strip()}")
    layers = {"host": Path(world.cfg_path), "fleet": Path(done.stdout.strip().splitlines()[-1])}
    root = Path(world.tmp).resolve()
    for name, path in layers.items():
        if not path.resolve().is_relative_to(root):
            raise OracleError(f"config layer {name} resolves outside the World: {path}")
    return layers


def _yaml_key(key: Any) -> str:
    """A mapping key as a JSON string that keeps its YAML type: a string as itself (one leading
    ``!`` doubled, so it never reads as a tag), anything else as ``!<type> <value>``."""
    if isinstance(key, str):
        return "!" + key if key.startswith("!") else key
    if key is None:
        return "!null"
    if isinstance(key, bool):
        return f"!bool {str(key).lower()}"
    if isinstance(key, int):
        return f"!int {key}"
    if isinstance(key, float):
        return f"!float {key!r}"
    if isinstance(key, dt.date):
        return f"!timestamp {key.isoformat()}"
    raise OracleError(f"config layer key {key!r} of type {type(key).__name__} has no JSON form")


def _yaml_typed(value: Any) -> Any:
    """Parsed YAML as JSON without erasing a type: JSON's own types pass through; a timestamp,
    binary, set or ordered map becomes a one-key ``{"!<tag>": ...}`` mapping (real keys that start
    with ``!`` are escaped by ``_yaml_key``); anything else raises ``OracleError``."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dt.date):  # datetime is a date
        return {"!timestamp": value.isoformat()}
    if isinstance(value, bytes):
        return {"!binary": base64.b64encode(value).decode()}
    if isinstance(value, (set, frozenset)):
        return {"!set": sorted(_yaml_key(v) for v in value)}
    if isinstance(value, dict):
        if type(value) is not dict:  # ``!!omap``: the order is part of the value
            return {"!omap": [[_yaml_key(k), _yaml_typed(v)] for k, v in value.items()]}
        return {_yaml_key(k): _yaml_typed(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_yaml_typed(v) for v in value]
    if isinstance(value, tuple):  # ``!!pairs``
        return {"!pairs": [_yaml_typed(v) for v in value]}
    raise OracleError(f"config layer value of type {type(value).__name__} has no JSON form")


def _parse_layer(text: str) -> Any:
    """One layer as bh parses it: ruamel ``YAML(typ="safe")`` (YAML 1.2, so ``yes`` is a string
    and ``017`` is 17), typed by ``_yaml_typed``. Unparseable text (a duplicate key ...) dumps as
    ``{"!unparseable": <text>}``."""
    try:
        parsed = YAML(typ="safe").load(text)
    except YAMLError:
        return {"!unparseable": text}
    return _yaml_typed(parsed)


def config_layers_dump(
    layers: Mapping[str, Path],
    *,
    normalize: Sequence[str] = BEAD_NORMALIZERS,
    scrub: Mapping[str, str] | None = None,
) -> Dumper:
    """Dump each named config layer (host ``config.yaml``, ``fleet.yaml`` ...) as parsed data.

    Parsed the way bh parses it (``_parse_layer``), so a reordered or re-commented file is not an
    effect (declared ``effects:yaml-parsed``) while a change of type is: ``yes`` against ``true``,
    ``017`` against ``0o17``, a date against the quoted string of a date, an int key against a
    string key. A missing layer is ``ABSENT`` so a port that never wrote it differs from one that
    did.
    """

    def dump() -> str:
        out: dict[str, Any] = {}
        for name, path in sorted(layers.items()):
            if not Path(path).is_file():
                out[name] = dict(ABSENT)
                continue
            out[name] = _parse_layer(Path(path).read_text(encoding="utf-8"))
        return _finish(canonical(out), normalize, scrub)

    declared = {
        "effects:yaml-parsed": _fp("yaml-parsed", "ruamel-safe-1.2", "typed-1"),
        **_norm_loosenings(normalize),
        **_scrub_loosenings(scrub),
    }
    return Dumper(dump, declared)


# --- request logs of fake services -------------------------------------------------------------


def fixture_public_key() -> str:
    """The fixture key's public half (base64 raw Ed25519), for ``verify_request_log``."""
    public = Ed25519PrivateKey.from_private_bytes(FIXTURE_KEY_SEED).public_key()
    return base64.b64encode(public.public_bytes_raw()).decode()


def _request_rows(service: Any) -> list[dict[str, Any]]:
    """Rows from either fake. FakeHqService logs ``(method, plane, query, body)``; the beads fake
    ``(method, path, query-dict, body)``. Both become ``{method, path, query, body}``."""
    rows = []
    for method, path, query, body in service.requests:
        query = dict(query) if isinstance(query, Mapping) else str(query)
        rows.append({"method": method, "path": path, "query": query, "body": body})
    return rows


def signed_request_log(
    service: Any,
    *,
    sign: bool = True,
    drop_keys: Iterable[str] = (),
    skip_paths: Iterable[str] = (),
    normalize: Sequence[str] = ("timestamp",),
    scrub: Mapping[str, str] | None = None,
) -> Dumper:
    """A dumper for a fake service's request log (fake HQ or fake ``bd serve``), in arrival order.

    NOTHING is dropped by default: a ``revision`` or head in a body is a CAS value and part of the
    behaviour. ``drop_keys`` (body keys, at any depth) and ``skip_paths`` (session negotiation the
    test did not exercise) are named by the caller and declared as loosenings; so are the
    normalizers (default: ``timestamp`` only).

    With ``sign`` (default) the text ends in ``signature: <base64 Ed25519>`` over the canonical
    log, made with the public FIXTURE key. That is a fixture-only, decorative integrity check: it
    makes a log self-describing and tamper-evident in a corpus, but the key is public, so it proves
    nothing about who produced the log. Ed25519 is deterministic, so two runs of the same
    behaviour give the same dump.
    """
    skip = set(skip_paths)
    drop = frozenset(drop_keys)

    def dump() -> str:
        rows = [_strip(r, drop) for r in _request_rows(service) if r["path"] not in skip]
        body = _finish(canonical(rows), normalize, scrub)
        if not sign:
            return body
        key = Ed25519PrivateKey.from_private_bytes(FIXTURE_KEY_SEED)
        return f"{body}signature: {base64.b64encode(key.sign(body.encode())).decode()}\n"

    declared = {**_norm_loosenings(normalize), **_scrub_loosenings(scrub)}
    if drop:
        declared[f"effects:drop_keys={','.join(sorted(drop))}"] = _fp("drop", *sorted(drop))
    if skip:
        declared[f"effects:skip_paths={','.join(sorted(skip))}"] = _fp("skip", *sorted(skip))
    return Dumper(dump, declared)


def verify_request_log(dump: str, public_key: str | None = None) -> bool:
    """True when ``dump``'s signature line verifies over its body under the fixture public key."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    body, sep, tail = dump.rpartition("signature: ")
    if not sep:
        return False
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key or fixture_public_key()))
    try:
        key.verify(base64.b64decode(tail.strip()), body.encode())
    except (InvalidSignature, ValueError):
        return False
    return True
