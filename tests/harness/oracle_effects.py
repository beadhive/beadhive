"""First-party effect dumpers for the replay oracle (bh-4bq1ed).

rust-anything saw only stdout and the cwd; bh's real side effects live elsewhere: bead state in
Dolt, git refs and worktree config outside the cwd, layered config files, and HTTP behind a
service client (docs/spikes/bh-y2pzwq-rust-anything-evaluation.md). ADR Decision 9 rule 1 makes
those effects part of recorded behaviour, so ``oracle_cases.record_case(effects_dumper=...)`` takes
a dumper built here and ``replay_case`` compares it, failing when a port prints the right stdout
and skips the effect.

A dumper is a zero-argument callable returning TEXT. Every dumper here is deterministic:

* keys are sorted and every collection is sorted by a stable key (or kept in the order the
  system itself guarantees, e.g. comments and request logs);
* volatile fields are dropped by NAME (``VOLATILE_KEYS``: timestamps, revisions) and the rest goes
  through named ``oracle_normalizers`` (default: timestamp, revision-hash, worktree-path), so the
  recorded names, not an ad hoc wildcard, say what was loosened;
* ``scrub`` replaces literal fixture roots (a World's tmp dir, an ssh key path) with a label.

Only the fixture is read: a ``harness.world.World`` (hermetic env, isolated shared Dolt server),
a ``harness.hive.Hive``, and the in-process ``FakeHqService`` / ``FakeBeadsService`` request logs.
Nothing here builds a fixture, opens the network or touches a live hive.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from harness import beads
from harness import oracle_normalizers as norms
from harness.oracle_normalizers import Normalizer

__all__ = [
    "ABSENT",
    "DEFAULT_NORMALIZERS",
    "FIXTURE_KEY_SEED",
    "IDENTITY_KEY_PREFIXES",
    "VOLATILE_KEYS",
    "beads_dump",
    "canonical",
    "compose",
    "config_layers_dump",
    "fixture_public_key",
    "git_dump",
    "request_log_dump",
    "signed_request_log",
    "verify_request_log",
]

#: What a layer that does not exist dumps as, so "the port never wrote the file" is a difference.
ABSENT = "<absent>"

#: Normalizers every dumper applies unless told otherwise. By name, so a reader can see them.
DEFAULT_NORMALIZERS: tuple[str, ...] = ("timestamp", "revision-hash", "worktree-path")

#: Keys dropped from a bead row: clock readings and content revisions that differ per run and say
#: nothing about WHAT the command did.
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

#: ``git config`` keys that form a worktree's identity and signing setup.
IDENTITY_KEY_PREFIXES: tuple[str, ...] = (
    "user.",
    "author.",
    "committer.",
    "gpg.",
    "commit.gpgsign",
    "tag.gpgsign",
    "core.hookspath",
    "extensions.worktreeconfig",
)

#: A FIXTURE key, never a real one: the 32-byte seed is public so any run reproduces the same
#: Ed25519 signature (RFC 8032 signatures are deterministic).
FIXTURE_KEY_SEED = bytes(range(32))


def _normalizers(names: Iterable[str]) -> tuple[Normalizer, ...]:
    return norms.resolve(names)


def _finish(text: str, normalize: Sequence[str], scrub: Mapping[str, str] | None) -> str:
    # Longest literal first so a root is not half-eaten by a shorter parent of it.
    for literal, label in sorted((scrub or {}).items(), key=lambda kv: -len(kv[0])):
        if literal:
            text = text.replace(literal, label)
    return norms.apply(_normalizers(normalize), text)


def canonical(value: Any) -> str:
    """Stable JSON: sorted keys, two-space indent, trailing newline."""
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, default=str) + "\n"


def _strip(value: Any, drop: frozenset[str]) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v, drop) for k, v in sorted(value.items()) if k not in drop}
    if isinstance(value, list):
        return [_strip(v, drop) for v in value]
    return value


def compose(**sections: Callable[[], str]) -> Callable[[], str]:
    """One effects dumper out of named sections, e.g. ``compose(beads=..., git=...)``.

    The sections render under ``== name ==`` headers in name order, so adding a section later is a
    visible difference and a port cannot hide an effect by omitting a dumper's output.
    """

    def dump() -> str:
        return "".join(f"== {name} ==\n{sections[name]()}" for name in sorted(sections))

    return dump


# --- beads -------------------------------------------------------------------------------------


def _bd_reader(repo: Path) -> Callable[..., Any]:
    return lambda *args: beads.bd_json(*args, cwd=repo)


def _as_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        for key in ("issues", "items", "gates"):
            if isinstance(value.get(key), list):
                return value[key]
        return [value]
    return [row for row in value or [] if isinstance(row, dict)]


def _dep_edge(owner: str, dep: Mapping[str, Any]) -> list[str]:
    source = dep.get("issue_id") or owner
    target = dep.get("depends_on_id") or dep.get("id") or ""
    return [source, str(dep.get("type") or dep.get("dependency_type") or ""), target]


def _bead_view(shown: dict[str, Any]) -> dict[str, Any]:
    comments = [
        {"author": c.get("author") or "", "text": c.get("text") or c.get("body") or ""}
        for c in shown.get("comments") or []
    ]
    deps = sorted(_dep_edge(shown["id"], d) for d in shown.get("dependencies") or [])
    kept = _strip(shown, VOLATILE_KEYS | {"comments", "dependencies", "dependents", "labels"})
    kept["labels"] = sorted(shown.get("labels") or [])
    kept["dependencies"] = deps
    kept["comments"] = comments
    return kept


def _alias_ids(report: dict[str, Any]) -> dict[str, Any]:
    ordered = sorted(
        report["beads"].items(),
        key=lambda kv: (kv[1].get("title", ""), kv[1].get("issue_type", ""), kv[0]),
    )
    mapping = {bead_id: f"bead-{n}" for n, (bead_id, _) in enumerate(ordered, start=1)}
    gates = sorted(report["gates"], key=lambda g: (g.get("title", ""), str(g.get("id"))))
    mapping.update({str(g.get("id")): f"gate-{n}" for n, g in enumerate(gates, start=1)})
    text = json.dumps({"beads": report["beads"], "gates": gates})
    for raw in sorted(mapping, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(raw)}(?![\w-])", mapping[raw], text)
    return json.loads(text)


def beads_dump(
    repo: Path,
    *,
    read: Callable[..., Any] | None = None,
    normalize: Sequence[str] = DEFAULT_NORMALIZERS,
    scrub: Mapping[str, str] | None = None,
    alias_ids: bool = True,
) -> Callable[[], str]:
    """Dump every bead of ``repo``'s store: fields, labels, dependency edges, comments and gates.

    ``read(*bd_args)`` returns parsed ``bd ... --json`` output (default: the harness's
    ``beads.bd_json`` against ``repo``, the World's isolated store). Ordering is by bead id, edges
    by (from, type, to); comments keep bd's own order (it is the history).

    bd mints a random id for every bead a run creates, so a rebuilt fixture would never match its
    recording. With ``alias_ids`` (default) each bead and gate id is rewritten to ``bead-N`` /
    ``gate-N`` in (title, type, id) order everywhere it appears (keys, edges, text); only two
    beads with the same title AND type could swap places. Turn it off for a fixed-id template.
    """
    reader = read or _bd_reader(repo)

    def dump() -> str:
        rows = _as_list(reader("list", "--all", "--limit", "0"))
        out: dict[str, Any] = {"beads": {}, "gates": []}
        for row in sorted(rows, key=lambda r: str(r.get("id"))):
            shown = _as_list(reader("show", row["id"]))
            full = {**row, **(shown[0] if shown else {})}
            full["comments"] = _as_list(reader("comments", row["id"])) or full.get("comments", [])
            out["beads"][full["id"]] = _bead_view(full)
        gates = _as_list(reader("gate", "list", "--all"))
        out["gates"] = [_strip(g, VOLATILE_KEYS) for g in gates]
        if alias_ids:
            out = _alias_ids(out)
        else:
            out["gates"].sort(key=lambda g: str(g.get("id")))
        return _finish(canonical(out), normalize, scrub)

    return dump


# --- git ---------------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    return done.stdout if done.returncode == 0 else ""


def _worktree_paths(repo: Path) -> list[Path]:
    paths = [
        Path(line.removeprefix("worktree "))
        for line in _git(repo, "worktree", "list", "--porcelain").splitlines()
        if line.startswith("worktree ")
    ]
    return sorted(paths)


def _identity_config(worktree: Path) -> list[list[str]]:
    # ``--list`` with no scope shows every layer visible from this worktree: the repo's shared
    # config plus its own ``config.worktree``. The origin tells them apart.
    entries: list[list[str]] = []
    for line in _git(worktree, "config", "--list", "--show-scope").splitlines():
        scope, _, kv = line.partition("\t")
        key, _, value = kv.partition("=")
        if scope in {"local", "worktree"} and key.lower().startswith(IDENTITY_KEY_PREFIXES):
            entries.append([scope, key, value])
    return sorted(entries)


def git_dump(
    repo: Path,
    *,
    normalize: Sequence[str] = DEFAULT_NORMALIZERS,
    scrub: Mapping[str, str] | None = None,
) -> Callable[[], str]:
    """Dump the git state a bh command leaves OUTSIDE its cwd.

    Per ``repo`` (any worktree of the repository): every ref with its object type and subject, each
    worktree's checked-out branch and ``detached``/``locked`` state, and each worktree's identity
    and signing config tagged by scope. Object ids are masked by the ``revision-hash`` normalizer,
    so a ref that points somewhere new shows as a changed subject or a missing ref, never as noise.
    """

    def dump() -> str:
        refs = [
            line.split("\0")
            for line in _git(
                repo,
                "for-each-ref",
                "--sort=refname",
                "--format=%(refname)%00%(objecttype)%00%(objectname)%00%(contents:subject)",
            ).splitlines()
        ]
        trees: list[dict[str, Any]] = []
        for path in _worktree_paths(repo):
            head = _git(path, "symbolic-ref", "-q", "HEAD").strip()
            trees.append(
                {
                    "path": str(path),
                    "head": head or "detached",
                    "identity": _identity_config(path),
                }
            )
        porcelain = [
            line
            for line in _git(repo, "worktree", "list", "--porcelain").splitlines()
            if line.startswith(("locked", "prunable", "bare"))
        ]
        report = {"refs": refs, "worktrees": trees, "worktree_flags": sorted(porcelain)}
        return _finish(canonical(report), normalize, scrub)

    return dump


# --- config layers -----------------------------------------------------------------------------


def config_layers_dump(
    layers: Mapping[str, Path],
    *,
    normalize: Sequence[str] = DEFAULT_NORMALIZERS,
    scrub: Mapping[str, str] | None = None,
) -> Callable[[], str]:
    """Dump each named config layer (host ``config.yaml``, ``fleet.yaml`` ...) as parsed data.

    Parsed, so a reordered or re-commented file is not an effect; a missing layer is ``ABSENT`` so
    a port that never wrote it differs from one that did. An unparseable layer dumps its raw text.
    """

    def dump() -> str:
        out: dict[str, Any] = {}
        for name, path in sorted(layers.items()):
            if not Path(path).is_file():
                out[name] = ABSENT
                continue
            text = Path(path).read_text(encoding="utf-8")
            try:
                out[name] = yaml.safe_load(text)
            except yaml.YAMLError:
                out[name] = {"raw": text}
        return _finish(canonical(out), normalize, scrub)

    return dump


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


def request_log_dump(
    service: Any,
    *,
    drop_keys: Iterable[str] = (),
    skip_paths: Iterable[str] = (),
    normalize: Sequence[str] = DEFAULT_NORMALIZERS,
    scrub: Mapping[str, str] | None = None,
) -> str:
    """The service's requests, in arrival order, as canonical text (before signing).

    Order is kept: it is the behaviour. ``drop_keys`` removes named volatile body keys (a nonce, a
    client-minted id); ``skip_paths`` drops session negotiation the test did not exercise.
    """
    skip = set(skip_paths)
    drop = VOLATILE_KEYS | frozenset(drop_keys)
    rows = [_strip(r, drop) for r in _request_rows(service) if r["path"] not in skip]
    return _finish(canonical(rows), normalize, scrub)


def signed_request_log(service: Any, **options: Any) -> Callable[[], str]:
    """A dumper for a fake service's request log, signed with the FIXTURE key.

    The text is the canonical log followed by ``signature: <base64 Ed25519>`` over those exact
    bytes. Ed25519 is deterministic, so two runs of the same behaviour give the same dump and any
    change to the log changes the signature line as well as the body.
    """

    def dump() -> str:
        body = request_log_dump(service, **options)
        key = Ed25519PrivateKey.from_private_bytes(FIXTURE_KEY_SEED)
        signature = base64.b64encode(key.sign(body.encode())).decode()
        return f"{body}signature: {signature}\n"

    return dump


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
