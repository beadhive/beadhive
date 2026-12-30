"""`bh release` — the release plane: the advisory merge order (bh-k2j8) and the guarded
version-bump flow (bh-ku9n9.7).

`bh release order` renders the strategy-preferred merge sequence the merger consults instead of
FCFS. It is strictly advisory and read-only — it reads the gated-ready set (`bd ready --gated`,
the beads whose review gate cleared) and orders it through the same scorer that sorts
`bh work ready --gated` (`release_order`), so the two never disagree about the sequence. The hard
counterpart — the `release-hold:` gate that blocks a `release:breaking` bead until a releaser
clears it — lives in plan/guard/work, not here.

THE BUMP FLOW — `preflight` / `attest` / `await` / `recover` / `preview` (bh-ku9n9.7, bh-0jndj)
==============================================================================================

This is the attested-green design (`docs/design/attested-green-adr.md`) applied one level up,
to the release itself. It exists because of a measured incident, the 0.11.5 release: a bump was
made, the push failed three times — once on the SSH socket dying mid-gate, twice on a genuinely
red suite — and each failure left a bump commit and a `v0.11.5` tag on local main with nothing
on the remote. Recovery was improvised mid-incident (bh-67utw).

**THE INVERSION, which is the whole point.** bh-67utw's rule is that a failed push is undoable
to a clean slate *if and only if the tag never left*. So the bump is the last safely reversible
moment, and green must be proven BEFORE it — never inside the push, where it is discovered only
after a tag already exists. Pushing main becomes a short check that green was already proven,
which is also what removes the ~371s idle socket that killed the connection (bh-53o8f).

    ┌─ green already proven for HEAD's tree?   `bh release preflight`   REFUSES if not
    │      (the land-time run under `work.validate.push-main` wrote it; nothing new runs here)
    ├─ `cz bump` — writes pyproject.toml + CHANGELOG.md + uv.lock + the tag
    │      ⇒ A NEW TREE, WITH NO ATTESTATION. This is the hole bh-1owpi named and did not
    │        solve; it is why a full gate landed at exactly the moment it hurt most.
    ├─ `bh release attest --background` — fires the gate on THAT new tree, detached, now
    ├─ `bh release await` — blocks on the verdict. GREEN ⇒ push. RED ⇒ refuse, undo is
    │      still safe because nothing has left.
    └─ ONE atomic push of main AND its tag (`git push --atomic`, scripts/push-main.sh) —
           both or neither, so "main landed without its tag" is not a reachable state.
       ══════════ THE TAG IS THE POINT OF NO RETURN ══════════
           everything above is reversible; nothing below is. `bh release recover` decides
           which side of that line you are on by MEASURING the remote with ls-remote.

**TWO READ-ONLY COMPANIONS, and one flag (bh-0jndj).** `attest --if-needed` is prove-or-skip
(`clean_checkout(reuse=True)`), which is what makes "prove this tree if it is not already proven"
something you can ask for deliberately — `just attest` — rather than only ever getting as a side
effect of whatever `bh work merge` last ran. `preview` is the forward-facing counterpart to
`recover`: the same ls-remote measurement, asked BEFORE the door instead of after it, plus the
green lookup and a PyPI check. It REPORTS all three and refuses none of them, because `preflight`
already owns refusing and a second refuser reachable by a different name is the confusion these
verbs exist to remove. Neither establishes anything the flow did not already establish.

**THE UNDO IS EXPLICIT.** ``recover`` remains read-only by default. Its ``--dry-run`` and
``--apply`` paths are bh-67utw's one guarded implementation of the local-only undo: every remote
ref is measured, the managed main worktree and exact bump/tag ancestry are proved, an allowlisted
release-file diff and backup ref fence the merge-preserving rewrite, and the remote is measured
again before the local tag is deleted. The rewrite is built in a detached temporary worktree
rooted at the exact planned head and retained under a recovery ref; one ref transaction then
CAS-installs it only if main, tag, backup, and staged ref are all still exact. Main is never
rebased in place, and rollback never overwrites a branch move this operation did not install.
The general-purpose `just push` tag handling and its "unfinished release" report is bh-zfvbp;
this module hands `scripts/push-main.sh` the tag and that script pushes both atomically.

**THE SAFETY PROPERTY, unchanged from bh-ku9n9.5.** There is no path here where a missing,
stale, red, corrupt, or ambiguous attestation lets a bump or a push proceed as though green were
proven. Every verb's failure direction is refusal, and the phase resolver is literally the same
function the pre-push hook uses (`prepush.push_main_cmd`), so the two can never disagree about
which command a verdict must have been earned under.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import typer

from . import bd_cli, config, private_paths, registry, validation_ledger, worktree
from . import release_order as ro

_PYTHON_RELEASE_PATHS = frozenset({"CHANGELOG.md", "pyproject.toml", "uv.lock"})
#: Every real bump also rewrites server.json (scripts/sync-mcp-version.py in the pre-bump hook).
_SERVER_JSON = "server.json"
#: A tree with a Cargo workspace moves the crate's version and lock in the same bump (ADR Decision
#: 6, bh-vhh6cu): both or neither, so a half-moved bump is never read as release metadata.
_CARGO_RELEASE_PATHS = frozenset({"Cargo.toml", "Cargo.lock"})
_RELEASE_METADATA_PATHS = _PYTHON_RELEASE_PATHS | _CARGO_RELEASE_PATHS | {_SERVER_JSON}


def _release_paths_ok(changed: set[str], parent_has_cargo: bool = False) -> bool:
    """The Python release files are required; server.json is optional; the Cargo pair moves
    together, and is REQUIRED when the parent tree already has a Cargo workspace (a Cargo-less
    bump in a Cargo tree would leave the crate version behind: no receipt)."""
    cargo = changed & _CARGO_RELEASE_PATHS
    if cargo not in (set(), set(_CARGO_RELEASE_PATHS)):
        return False
    if parent_has_cargo and not cargo:
        return False
    return _PYTHON_RELEASE_PATHS <= changed <= _RELEASE_METADATA_PATHS


def _git_blob(repo: Path, rev: str, path: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{rev}:{path}"], capture_output=True, check=False
    )
    if result.returncode != 0:
        raise ValueError(f"cannot read {path} at {rev[:12]}")
    return result.stdout


def _without_project_version(payload: dict) -> dict:
    import copy

    normalized = copy.deepcopy(payload)
    normalized.get("project", {}).pop("version", None)
    return normalized


def _without_self_lock_version(payload: dict) -> dict:
    import copy

    normalized = copy.deepcopy(payload)
    matches = [row for row in normalized.get("package", []) if row.get("name") == "beadhive"]
    if len(matches) != 1:
        raise ValueError("uv.lock must contain exactly one beadhive package")
    matches[0].pop("version", None)
    return normalized


def _without_workspace_version(payload: dict) -> dict:
    import copy

    normalized = copy.deepcopy(payload)
    normalized.get("workspace", {}).get("package", {}).pop("version", None)
    return normalized


def _workspace_members_moved_in_step(
    before_lock: dict, after_lock: dict, before_crate: object, version: str
) -> tuple[dict, dict] | None:
    """Both locks with the lockstep workspace members' versions removed, or None when one lags.

    A workspace (path) member is a lock row with no `source`. Every member that inherits the
    workspace version (`version.workspace = true`: `beadhive`, and the publish=false
    `bd-api-v0-client-gen`) moves with the bump; the release hook's
    `cargo update -p beadhive --offline` rewrites them all. A member at the old workspace version
    must now be at `version` (a lagging one is a stale lock, not a version bump); a member on its
    own fixed version must not move at all, so its version is left in for the comparison."""
    import copy

    before, after = copy.deepcopy(before_lock), copy.deepcopy(after_lock)

    def members(payload: dict) -> dict[str, list[dict]]:
        rows: dict[str, list[dict]] = {}
        for row in payload.get("package", []):
            if "source" not in row:
                rows.setdefault(str(row.get("name")), []).append(row)
        return rows

    after_members = members(after)
    for name, rows in members(before).items():
        moved = after_members.get(name, [])
        if len(rows) != 1 or len(moved) != 1:
            return None  # a member added, removed or duplicated: not a version bump
        if rows[0].get("version") != before_crate:
            continue  # its own fixed version: compared as is below
        if moved[0].get("version") != version:
            return None
        rows[0].pop("version", None)
        moved[0].pop("version", None)
    return before, after


def _cargo_bump_is_version_only(main: Path, parent: str, sha: str, version: str) -> bool:
    """Cargo.toml moved only `[workspace.package] version`, Cargo.lock only the versions of the
    workspace members that inherit it (all of them, in step), and both now say `version` (the
    pyproject version of the same commit)."""
    try:
        before_toml = tomllib.loads(_git_blob(main, parent, "Cargo.toml").decode())
        after_toml = tomllib.loads(_git_blob(main, sha, "Cargo.toml").decode())
        before_lock = tomllib.loads(_git_blob(main, parent, "Cargo.lock").decode())
        after_lock = tomllib.loads(_git_blob(main, sha, "Cargo.lock").decode())
    except (ValueError, UnicodeDecodeError):  # added/removed or unparsable ⇒ not a version bump
        return False
    crate = after_toml.get("workspace", {}).get("package", {}).get("version")
    before_crate = before_toml.get("workspace", {}).get("package", {}).get("version")
    locked = [
        r.get("version") for r in after_lock.get("package", []) if r.get("name") == "beadhive"
    ]
    if crate != version or locked != [version]:
        return False
    stripped = _workspace_members_moved_in_step(before_lock, after_lock, before_crate, version)
    if stripped is None:
        return False
    return (
        _without_workspace_version(before_toml) == _without_workspace_version(after_toml)
        and stripped[0] == stripped[1]
    )


def _server_json_is_version_only(main: Path, parent: str, sha: str) -> bool:
    """server.json moved only its version fields and the launch pin (the shared content judge)."""
    from .version_bump_judge import PYPROJECT, SERVER_JSON, YES, judge_version_bump

    try:
        changes = {
            path: (_git_blob(main, parent, path).decode(), _git_blob(main, sha, path).decode())
            for path in (PYPROJECT, SERVER_JSON)
        }
    except (ValueError, UnicodeDecodeError):
        return False
    return judge_version_bump(changes)[0] == YES


def _server_json_names_version(main: Path, sha: str, version: str) -> bool:
    """server.json at `sha`, when the tree has one, names `version` in each field
    `scripts/sync-mcp-version.py` sets: the top-level `version` and every package's.

    The version-only judge above passes a server.json the bump left UNTOUCHED, so without this a
    receipt could carry a bump whose registry metadata still names the previous release, caught
    only after the tag push by release.yml's `sync-mcp-version.py --check` (bh-lnjw6p, N-b)."""
    try:
        blob = _git_blob(main, sha, _SERVER_JSON)
    except ValueError:  # this tree has no server.json: nothing to keep in step
        return True
    try:
        data = json.loads(blob.decode())
    except ValueError:  # undecodable or unparsable: not a release bump we can vouch for
        return False
    packages = data.get("packages", []) if isinstance(data, dict) else None
    return (
        isinstance(packages, list)
        and data.get("version") == version
        and all(isinstance(p, dict) and p.get("version") == version for p in packages)
    )


_CHANGELOG = "CHANGELOG.md"
_HEADING = re.compile(r"^(#{1,6})[ \t]+\S")


def _names_version(line: str, version: str) -> bool:
    """``line`` names ``version`` as a whole token (``v0.54.2`` or ``0.54.2``, not ``0.54.20``)."""
    return re.search(rf"(?<![\w.])v?{re.escape(version)}(?![\w.+-])", line) is not None


def _is_release_section(block: list[str], version: str) -> bool:
    """``block`` is exactly one changelog section for ``version``: its first non-blank line is a
    heading naming the version, and no later line opens a heading at that level or above."""
    lines = [line.rstrip("\r\n") for line in block]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return False
    head = _HEADING.match(lines[0])
    if head is None or not _names_version(lines[0], version):
        return False
    level = len(head.group(1))
    return not any(
        (other := _HEADING.match(line)) is not None and len(other.group(1)) <= level
        for line in lines[1:]
    )


def _changelog_adds_only_section(before: str, after: str, version: str) -> bool:
    """The bump's changelog change is the release's own generated section and nothing else.

    True only when ``after`` is ``before`` with ONE contiguous block inserted (every line of
    ``before`` kept, byte for byte and in order), that block is a single section whose heading
    names ``version`` (:func:`_is_release_section`), and ``before`` had no heading for that
    version yet.  Any edit to existing changelog text, a second section or a section for another
    version is a real documentation change (bh-5ctrpz)."""
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    added = len(new) - len(old)
    if added <= 0 or any(_HEADING.match(line) and _names_version(line, version) for line in old):
        return False
    prefix = 0
    while prefix < len(old) and old[prefix] == new[prefix]:
        prefix += 1
    # A pure insertion keeps new[:i] == old[:i] and new[i + added:] == old[i:]: every i up to the
    # common prefix is a candidate (blank lines make the boundary ambiguous).
    return any(
        new[i + added :] == old[i:] and _is_release_section(new[i : i + added], version)
        for i in range(prefix, -1, -1)
    )


def _names_changelog(key) -> bool:
    """The key's selectors name ``CHANGELOG.md`` itself (one selector line), so the hive has
    declared that this key reads the changelog: a release section is never carried for it."""
    return any(
        line.strip() == _CHANGELOG
        for value in (getattr(key, "selectors", None) or {}).values()
        for line in str(value).splitlines()
    )


def _changelog_section_only(main: Path, parent: str, sha: str, version: str) -> bool:
    """:func:`_changelog_adds_only_section` for the bump's ``CHANGELOG.md`` (False on any doubt)."""
    try:
        before = _git_blob(main, parent, _CHANGELOG).decode()
        after = _git_blob(main, sha, _CHANGELOG).decode()
    except (ValueError, UnicodeDecodeError):
        return False
    return _changelog_adds_only_section(before, after, version)


def _release_metadata_receipt(entry, main: Path, parent: str, sha: str, keys):
    """Return a narrow receipt only for the exact semantic shape of a release bump."""
    from .modules.work.domain.impact import ImpactReceipt, KeyEvidence

    changed = subprocess.run(
        ["git", "-C", str(main), "diff", "--name-only", parent, sha],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    parent_has_cargo = (
        subprocess.run(
            ["git", "-C", str(main), "cat-file", "-e", f"{parent}:Cargo.toml"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    if not _release_paths_ok(set(changed), parent_has_cargo):
        return None
    if _SERVER_JSON in changed and not _server_json_is_version_only(main, parent, sha):
        return None
    before_project = tomllib.loads(_git_blob(main, parent, "pyproject.toml").decode())
    after_project = tomllib.loads(_git_blob(main, sha, "pyproject.toml").decode())
    before_lock = tomllib.loads(_git_blob(main, parent, "uv.lock").decode())
    after_lock = tomllib.loads(_git_blob(main, sha, "uv.lock").decode())
    before_version = str(before_project.get("project", {}).get("version", ""))
    after_version = str(after_project.get("project", {}).get("version", ""))
    lock_versions = [
        str(row.get("version", ""))
        for row in after_lock.get("package", [])
        if row.get("name") == "beadhive"
    ]
    if (
        not before_version
        or before_version == after_version
        or lock_versions != [after_version]
        or _without_project_version(before_project) != _without_project_version(after_project)
        or _without_self_lock_version(before_lock) != _without_self_lock_version(after_lock)
        or not _server_json_names_version(main, sha, after_version)
        or (
            set(changed) & _CARGO_RELEASE_PATHS
            and not _cargo_bump_is_version_only(main, parent, sha, after_version)
        )
    ):
        return None
    # The changelog is the bump's one content change.  Only its own generated section, prepended
    # to a byte-identical history, is release metadata (bh-5ctrpz): then docs carries like every
    # other key.  Any other changelog edit is a real documentation change and docs runs; a key
    # whose selectors name CHANGELOG.md itself always runs on it.
    section_only = _changelog_section_only(main, parent, sha, after_version)
    reasons: dict[str, str] = {}
    for key in keys:
        if _names_changelog(key):
            reasons[key.name] = f"its selectors name {_CHANGELOG}, which the release changed"
        elif key.name == "docs" and not section_only:
            reasons[key.name] = "release changelog changed beyond its own release section"
    names = tuple(key.name for key in keys)
    invalidated = tuple(name for name in names if name in reasons)
    unaffected = tuple(name for name in names if name not in reasons)
    evidence = {
        name: KeyEvidence(
            reason=reasons.get(name)
            or (
                f"release changelog: only the {after_version} section was added"
                if name == "docs"
                else "version metadata only"
            )
        )
        for name in names
    }
    return ImpactReceipt(
        backend="release-metadata",
        backend_version="1",
        base_tree=validation_ledger.tree_of(entry, parent),
        head_tree=validation_ledger.tree_of(entry, sha),
        changed_paths=tuple(changed),
        unowned_paths=(),
        global_inputs_hit=(),
        invalidated_keys=invalidated,
        unaffected_keys=unaffected,
        evidence=evidence,
    )


# `prepush` is imported per-call, not here: it pulls `guard` + `host_fence` (~14ms measured) and
# `cli.py` imports THIS module at startup, so a top-level import would tax every `bh` invocation
# for four verbs nobody runs in a loop. Same choice cli.py already makes for its own hook verb.

app = typer.Typer(
    no_args_is_help=True, help="Release plane: merge-order views and the guarded bump flow."
)

_HIVE = typer.Option("", "--hive", help="target hive (default: cwd's hive)")
_REV = typer.Argument("HEAD", metavar="REV", help="the revision whose TREE the verdict is about")
_GATE = typer.Option(
    "",
    "--gate",
    metavar="CMD",
    help="the command the caller believes the gate is; `work.validate.push-main` must resolve to "
    "exactly this or every verb here refuses (a phase naming a weaker command is not a verdict "
    "about this gate)",
)

#: The background bump-gate marker, beside the ledger in the hive's git dir. Untracked, local,
#: dies with the clone — it holds no verdict, only enough to tell "still running" from "died
#: without recording one". The VERDICT always comes from the ledger.
# Kept as compatibility inputs only.  New control state belongs below the common
# git directory and diagnostic output below the shared primary checkout.
BUMP_GATE_FILENAME = "bh-release-bump-gate.json"
BUMP_GATE_LOG = "bh-release-bump-gate.log"


def _impact_tag(bead: dict) -> str:
    """A compact `release:/wave:` tag for a bead's order line ('unclassified' when unlabeled)."""
    impact = ro.release_impact(bead)
    if not impact:
        return "unclassified"
    wave = ro.wave_name(bead)
    return f"{impact}" + (f" (wave:{wave})" if wave else "")


@app.command("order")
def order(hive: str = _HIVE):
    """Show the strategy-preferred merge sequence over the gated-ready set — read-only, advisory.

    Consults the same scorer that sorts `bh work ready --gated` (`release.strategy` /
    `release.fix_churn_budget`), so the merger sees the order it would merge in. Unclassified ready
    beads (no `release:` label) list after the ordered ones. Empty when nothing is gated-ready."""
    cfg = config.load()
    cwd = registry.hive_dir_for(cfg, hive)
    entry = registry.entry_for_dir(cfg, cwd)
    strategy = config.release_strategy(cfg, entry)
    budget = config.release_fix_churn_budget(cfg, entry)

    beads = bd_cli.ready_rows(cwd, ["--gated", "--limit", "0"]) or []
    by_id = {str(b.get("id") or ""): b for b in beads}
    sequence = ro.merge_sequence(beads, strategy=strategy, fix_churn_budget=budget)

    typer.echo(f"release order — strategy: {strategy}, fix_churn_budget: {budget}")
    if not sequence:
        typer.echo("  (nothing gated-ready to order)")
        return
    for n, bead_id in enumerate(sequence, 1):
        typer.echo(f"  {n}. {bead_id}  [{_impact_tag(by_id.get(bead_id, {}))}]")


# ── the guarded bump flow (bh-ku9n9.7) ────────────────────────────────────────────────────────
#
# EXIT-CODE CONTRACT, one shape for every verb below, because a release decision that cannot
# tell its three answers apart is how the 0.11.5 incident produced a confident wrong sentence
# (bh-dt2d9, scripts/push-main.sh's header):
#
#     0  proven — a measured fact says yes
#     1  refused — a measured fact says no
#     2  the half-done release: main is published, its tag is not (recover only)
#     3  COULD NOT MEASURE — never folded into 1. "I could not look" is its own answer.

REFUSED, HALF_DONE, UNMEASURABLE = 1, 2, 3


def _resolve(hive_id: str, gate_cmd: str):
    """`(entry, cmd, "")` for the target hive's `push-main` phase, or `(None, "", detail)`.

    The one entry point every verb below shares — and it resolves the command through
    `prepush.push_main_cmd`, the SAME resolver the pre-push hook uses, so a bump can never be
    proven against a command a push would not accept.

    The blanket `except` matches `check_push_main`'s and for the same reason: every caller's
    failure direction is REFUSE, so swallowing a surprise into a refusal is strictly safer than
    letting it out — and a traceback is a worse thing to hand an operator mid-release than a
    sentence naming what broke."""
    from . import prepush

    try:
        cfg = config.load()
        entry = registry.resolve_hive(cfg, hive_id) if hive_id else registry.current_hive(cfg)
        if not entry:
            return None, "", f"• no managed hive for {hive_id or 'cwd'}"
        cmd, refusal = prepush.push_main_cmd(cfg, entry, gate_cmd)
        return (None, "", refusal) if refusal else (entry, cmd, "")
    except Exception as exc:  # noqa: BLE001 — ANY failure means "refuse", never "proceed"
        return None, "", f"• could not resolve the gate ({type(exc).__name__}: {exc})"


def _check_release(
    rev: str, hive: str, gate: str, on_miss: str, *, release_exact: bool = False
) -> tuple[bool, str]:
    """Keys releases prove their configured profile; legacy releases retain push gate lookup.

    ``release_exact`` is passed by ``preflight`` and by nothing else (trust ADR Amendment RX,
    RX.3 step 3): only there, and only when the config accepts ``release-exact`` for the hive
    (:func:`selective_validation.release_exact_accepted`) and REV is the integration branch's
    tip, is R handed to the predicate, so a key with no local verdict may stand on an accepted
    ``release-exact`` attestation of R re-verified now.  ``preview`` passes nothing and so do
    ``await``, the bump-parent check and the pre-push hook: they stay ``finish``, local.

    There, and only when R's read refuses, the host's ``release.preflight_defers_to_push``
    may stand B's mandatory proof at the release push in for R's (:func:`_deferred_to_push`)."""
    from . import prepush, selective_validation

    try:
        entry, _cmd, refusal = _resolve(hive, gate)
        if refusal:
            return False, refusal
        cfg = config.load()
        if config.gate_model(cfg, entry) == "keys" and selective_validation.configured(cfg, entry):
            release_commit = _release_candidate(cfg, entry, rev) if release_exact else None
            if release_commit is not None:
                ok, detail, sources = _check_release_exact(entry, cfg, rev, release_commit, on_miss)
                if ok:
                    return ok, detail
                return _deferred_to_push(entry, cfg, release_commit, detail, sources)
            if selective_validation.attested_green(entry, cfg, rev, "release"):
                return True, f"✓ attested green: release profile for {rev[:12]}"
            return False, f"• no green release profile for {rev[:12]} — {on_miss}"
        return prepush.check_push_main(rev, hive_id=hive, gate_cmd=gate, on_miss=on_miss)
    except Exception as exc:
        return False, f"• release proof lookup failed ({type(exc).__name__}: {exc}) — {on_miss}"


def _deferred_to_push(
    entry, cfg, release_commit: str, refusal: str, sources: dict[str, tuple[bool, str]]
) -> tuple[bool, str]:
    """The preflight's R read refused (``refusal``, with its per-key ``sources`` from
    :func:`_check_release_exact`): may the bump go ahead on B's proof at the release push
    instead (bh-er64ua)?

    Only when this host opts in (``release.preflight_defers_to_push``, default off, read from
    the HOST layer only) and step 2 of trust ADR Amendment RX is on for the hive
    (:func:`_release_push_on`, which needs ``release-exact`` accepted, RX.6): then ``just
    release`` refuses before any push unless every release key of B has a proof (B's own
    ``release-exact`` run for accepted keys, a local run for the rest;
    :func:`release_push_prepare`), so a MISSING proof at R is a fail-early check only.  What
    defers is exactly that and nothing else (:func:`_not_deferrable`).  Every other case
    returns ``refusal`` (off: byte for byte today's)."""
    if not config.release_preflight_defers_to_push():
        return False, refusal
    if not _release_push_on(cfg, entry):
        return False, (
            f"{refusal}\n  · release.preflight_defers_to_push is on, but release-exact step 2 "
            "(release_push, RX.6) is off for this hive: R's proof is still required"
        )
    why = _not_deferrable(entry, cfg, release_commit, sources)
    if why:
        return False, f"{refusal}\n  · release.preflight_defers_to_push is on, but {why}"
    lines = [line for line in refusal.splitlines()[1:] if line.startswith("    ")]
    head = (
        f"→ R {release_commit[:12]} not proven: B's release-exact run and the release push will "
        "prove every release key of B before the push (release.preflight_defers_to_push, "
        "RX.6); `just release` refuses, with nothing pushed, if one is left without proof"
    )
    return True, "\n".join([head, *lines])


def _not_deferrable(
    entry, cfg, release_commit: str, sources: dict[str, tuple[bool, str]]
) -> str | None:
    """Why R's refusal is NOT only release keys without proof, or ``None`` when it is.

    Defers only when the read produced one line per required release key, at least one key
    failed, and every failing key has no proof at all (no local verdict, no accepted
    ``release-exact`` attestation of R; :func:`selective_validation.source_without_proof`).
    So it keeps the refusal for:

    * no per-key lines (an unresolved tree, an empty catalog, a disabled key: the predicate
      refuses before reading any key, and B's read at ``just release`` would refuse the same
      way, only later);
    * no key missing (every key has a source, so the catalog drift or always-run check failed);
    * a local CURRENT verdict at R that is not green (a measured red is not a missing proof).

    Then, because ``attested_green`` runs its catalog drift and always-run checks only once
    every key is green, both run here on R exactly as they would for a proven R: a drifted
    catalog or a failing always-run set at R refuses now rather than at ``just release``.
    The always-run set runs in the hive's clone, whose HEAD is R at the preflight, the same rev
    today's green read checks it at."""
    from . import selective_validation

    required = {key.name for key in selective_validation.required_keys(entry, cfg, "release")}
    if not sources or set(sources) != required:
        return (
            "R's release read gave no result per release key (an unresolved tree, an empty "
            "catalog or a disabled key): there is no missing proof for B's to stand in for"
        )
    failing = {name: text for name, (good, text) in sources.items() if not good}
    if not failing:
        return (
            "every release key of R has a proof and the catalog drift or always-run check "
            "failed: B's proof does not stand in for that"
        )
    red = sorted(
        n for n, text in failing.items() if not selective_validation.source_without_proof(text)
    )
    if red:
        return (
            f"R has a local verdict that is not green for {', '.join(red)}: a measured red is "
            "not a missing proof"
        )
    tree = validation_ledger.tree_of(entry, release_commit)
    if not selective_validation.catalog_ok(entry, cfg, tree):
        return "the catalog drift check fails at R: B's proof does not stand in for that"
    if not validation_ledger.always_run_ok(entry, cfg):
        return "the always-run check fails at R: B's proof does not stand in for that"
    return None


def _commit_of(main: Path, rev: str) -> str:
    """REV as a full commit id in ``main`` (``--verify``: never echo an unknown hex back), or
    ``""``."""
    res = subprocess.run(
        ["git", "-C", str(main), "rev-parse", "--verify", "-q", f"{rev}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def _integration_tip(cfg, entry, main: Path) -> tuple[str, str]:
    """``(branch, tip commit)`` of the hive's integration branch in ``main`` (``""`` unreadable)."""
    branch = str(config.integration_branch(cfg, entry) or "").removeprefix("refs/heads/")
    return branch, (_commit_of(main, f"refs/heads/{branch}") if branch else "")


def _release_candidate(cfg, entry, rev: str) -> str | None:
    """The preflight's R (trust ADR Amendment RX, R1 and R5), or ``None`` for today's read.

    ``None`` -- before anything past the config is read -- unless the config accepts
    ``release-exact`` for this hive.  Then REV must resolve to the integration branch's tip: a
    commit that is not the tip gets no candidate (``finish``, the local ledger only)."""
    from . import selective_validation

    if not selective_validation.release_exact_accepted(cfg, entry):
        return None
    main = registry.hive_dir(entry)
    commit = _commit_of(main, rev)
    branch, tip = _integration_tip(cfg, entry, main)
    if not commit or commit != tip:
        typer.echo(
            f"· release-exact: {rev[:12]} is not the tip of {branch or 'the integration branch'}"
            " — reading the local ledger only",
            err=True,
        )
        return None
    return commit


def _check_release_exact(entry, cfg, rev: str, release_commit: str, on_miss: str):
    """The release profile for R with the ``release-exact`` source (RX.3 steps 3-4): the verdict
    and one line per key naming the proof it rests on (local current, local carried, or a
    ``release-exact`` attestation with its run) or, on a refusal, why it has none -- and the
    per-key ``sources`` those lines came from, for :func:`_deferred_to_push` to reuse."""
    from . import selective_validation

    sources: dict[str, tuple[bool, str]] = {}
    ok = selective_validation.attested_green(
        entry, cfg, rev, "release", release_commit=release_commit, sources=sources
    )
    lines = [
        f"    {'✓' if good else '✗'} {name}: {text}"
        for name, (good, text) in sorted(sources.items())
    ]
    if ok:
        head = (
            f"✓ attested green: release profile for {rev[:12]} (R {release_commit[:12]}; "
            "release-exact read)"
        )
        return True, "\n".join([head, *lines]), sources
    missing = sorted(name for name, (good, _text) in sources.items() if not good)
    why = (
        f"  without proof: {', '.join(missing)}"
        if missing
        else "  every key has a source, but the catalog drift or always-run check failed"
    )
    refusal = "\n".join([f"• no green release profile for {rev[:12]} — {on_miss}", why, *lines])
    return False, refusal, sources


def _marker_path(entry) -> Path | None:
    """Canonical bump-gate control path, without creating anything.

    The common git directory makes this one record visible to linked worktrees.
    ``_read_marker`` is deliberately read-only, including in recovery previews.
    """
    return private_paths.git_private_path(registry.hive_dir(entry), "release", "bump-gate.json")


def _legacy_marker_path(entry) -> Path | None:
    """The pre-migration marker location, retained only as a read fallback."""
    git_dir = registry.hive_dir(entry) / ".git"
    return git_dir / BUMP_GATE_FILENAME if git_dir.is_dir() else None


def _marker_paths(entry) -> tuple[Path, ...]:
    """Canonical-first marker candidates; omit unavailable or duplicate paths."""
    paths = tuple(path for path in (_marker_path(entry), _legacy_marker_path(entry)) if path)
    return tuple(dict.fromkeys(paths))


def _gate_log_path(entry, tree: str) -> Path | None:
    """Canonical diagnostic artifact path, without creating its root."""
    return private_paths.repo_private_path(
        registry.hive_dir(entry), "release", "bump-gates", tree, "gate.log"
    )


def _legacy_gate_log_path(entry) -> Path | None:
    """Pre-migration diagnostic artifact, read-only compatibility input."""
    git_dir = registry.hive_dir(entry) / ".git"
    return git_dir / BUMP_GATE_LOG if git_dir.is_dir() else None


def _marker_log(entry, marker: dict, tree: str) -> str:
    """Best diagnostic log path, canonical-first; absence never affects a verdict."""
    for path in (_gate_log_path(entry, tree), _legacy_gate_log_path(entry)):
        if path is not None and path.is_file():
            return str(path)
    recorded = marker.get("log")
    return str(recorded) if recorded else "(no log recorded)"


def _write_atomic(path: Path, payload: str) -> bool:
    """Install a small control record atomically, returning false on any safe failure."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temporary, path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
    except OSError:
        return False
    return True


def _read_marker(entry) -> dict:
    """The marker as a dict; `{}` on absent/corrupt/wrong-shape — a marker that cannot be read
    is a marker that is not there, and "not there" is never permission for anything.

    The `is_file()` guard matters beyond ruling out a directory: a FIFO at this path makes
    `Path.read_text()` block forever rather than raise, which neither exception clause below
    catches — inherited from bh-ku9n9.7, shared by both callers of this function through
    `_marker_for_tree`. Nothing creates a FIFO here today, but "unreadable in bounded time" is
    exactly the "not there" case this function already exists to collapse everything else into,
    and a `just push` that never returns is the worst kind of failure to debug."""
    for path in _marker_paths(entry):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return {}


def _marker_for_tree(entry, rev: str) -> tuple[dict | None, str]:
    """`(marker, tree)` for REV — `marker` is None when there is none, it's unreadable, or it
    names a different tree than REV's own (always returned too, so a caller needing it for a
    message doesn't resolve it twice).

    THE ONE TEST. `await` waits on this and `just push`'s pre-flight refusal (bh-8c2yo) answers
    from it immediately, without waiting — factored out so the two can never disagree about
    what "a bump gate is pending for this tree" means."""
    tree = validation_ledger.tree_of(entry, rev)
    marker = _read_marker(entry)
    return (marker if marker.get("tree") == tree else None), tree


def _still_running(marker: dict) -> bool | None:
    """True/False for "is the background gate process alive?", or **None for "cannot tell"** —
    a marker from another host, or one with no usable pid. Cannot-tell is deliberately its own
    answer: `await` keeps waiting on it rather than declaring a run dead that may be fine."""
    from . import host

    pid = marker.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return None
    if marker.get("host") and marker.get("host") != host.host_id():
        return None  # someone else's pid space — this host's os.kill would answer about nothing
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return None  # it exists but isn't ours, or the query failed: not evidence of death
    return True


def origin_verdict(hive: str, push_remote: str | None = None):
    """:func:`release_origin.check` for the hive named (or the cwd's). Anything unresolvable is
    "not shared", matching :func:`beadhive.worktree.shared_integration_active`'s fail-closed
    direction."""
    from . import release_origin

    try:
        cfg = config.load()
        entry = registry.resolve_hive(cfg, hive) if hive else registry.current_hive(cfg)
    except Exception:  # noqa: BLE001 - unresolvable hive: nothing to fetch, not shared
        return release_origin.OriginVerdict(release_origin.PROCEED, False)
    if not entry:
        return release_origin.OriginVerdict(release_origin.PROCEED, False)
    return release_origin.check(cfg, entry, push_remote, paths_ok=_release_paths_ok)


def _require_origin(hive: str) -> None:
    """Shared integration only (bh-ox5obz): refuse unless the fetched origin tip equals the local
    tip, so the release never goes out over commits other frames pushed. A hive not in shared mode
    is untouched — nothing is fetched. See :mod:`beadhive.release_origin`."""
    verdict = origin_verdict(hive)
    if verdict.ok:
        if verdict.shared:
            typer.echo(verdict.detail)
        return
    typer.echo(verdict.detail, err=True)
    raise typer.Exit(REFUSED)


@app.command("preflight")
def preflight(rev: str = _REV, gate: str = _GATE, hive: str = _HIVE):
    """PROVE this tree is already green, then let the bump happen. Exit 0 = proven; refuse other.

    The pre-flight check for `cz bump`, and the reason the whole flow is ordered the way it is
    (bh-67utw): a bump is only safely reversible until its tag leaves, so the expensive proof
    belongs BEFORE it, not inside the push that discovers a red suite after a tag already exists.

    **THIS VERB NEVER ESTABLISHES GREEN — it only reads a verdict.** That is not a limitation,
    it is the design: the land-time run (`work.validate.molecule` / `.merge-main`) already tested
    this exact tree, and pointing `work.validate.push-main` at the same command is what makes
    that run count here for free (`docs/design/attested-green-adr.md`). If you need to establish
    green rather than reuse it, that is `bh release attest`, which is a separate act on purpose.

    Exit 1 on **everything else** — a miss, a stale entry, a red verdict, a malformed record, an
    unconfigured or mismatched `work.validate.push-main`, no hive, an unresolvable rev, any
    exception. There is no flag that turns a refusal into a pass; the way to bump without proof
    is to not call this verb, which is a visible choice rather than a silent one."""
    _require_origin(hive)
    ok, detail = _check_release(rev, hive, gate, "THE BUMP IS REFUSED", release_exact=True)
    typer.echo(detail, err=not ok)
    if ok:
        return
    typer.echo(
        "\n✗ refusing to bump: nothing proves this tree is green.\n"
        "  A bump is the LAST safely reversible moment (bh-67utw) — once its tag reaches the\n"
        "  remote the release workflow may already have fired and the undo path is closed. So\n"
        "  green is proven here, before the tag exists, not inside the push that would discover\n"
        "  a red suite too late.\n"
        "  Either land through `bh work merge` (its clean-checkout run writes the verdict this\n"
        "  reads) or establish one directly:\n"
        # NAME THE RECIPE FIRST (bh-k5te9). This is the one message an operator actually hits on
        # the unattested path, and `just attest` is what the justfile's commitment ladder teaches
        # — idempotent, so it is cheap on an already-proven tree. The verb stays named right
        # under it: the suggestion is a string, not a dependency on the justfile, and anyone not
        # using `just` still needs the thing the recipe calls.
        "      just attest                  (idempotent — cheap on an already-proven tree)\n"
        f"      {config.BINARY_ALIAS} release attest {rev}   (the underlying verb)",
        err=True,
    )
    raise typer.Exit(REFUSED)


@app.command("attest")
def attest(
    rev: str = _REV,
    gate: str = _GATE,
    hive: str = _HIVE,
    background: bool = typer.Option(
        False,
        "--background",
        help="fire the gate detached and return immediately; `bh release await` blocks on the "
        "verdict later. This is what the bump uses — see the verb's docstring.",
    ),
    if_needed: bool = typer.Option(
        False,
        "--if-needed",
        help="skip the run when this tree already has a fresh green verdict for the gate command "
        "— prove-or-skip, which is what makes `attest` idempotent and cheap to warm a tree with. "
        "A miss still runs the full gate. Ignored under `--background`, whose whole job is a tree "
        "that by construction has no verdict.",
    ),
):
    """RUN the `push-main` gate against REV's tree from a clean checkout and record the verdict.

    **Why the bump needs this at all.** `cz bump` writes `pyproject.toml`, `CHANGELOG.md` and
    `uv.lock`, so the release commit is a NEW TREE that nothing has ever attested — a guaranteed
    full-gate miss at precisely the moment it costs most. The fix is the same pattern one level
    up: fire the gate on the new tree the instant it exists (`--background`), do the rest of the
    release meanwhile, and have the push WAIT on that verdict instead of establishing green
    inside a hook holding an idle socket open (bh-53o8f).

    The run itself is `worktree.clean_checkout` — the sound ledger writer: a throwaway detached
    worktree at REV, the hive's `verify: true` init rules run against that checkout so the
    environment is established FROM THE TREE, then the command, then the verdict recorded under
    the tree that actually validated. Nothing bespoke; a bump-tree attestation is the same object
    a land-time run produces, which is exactly why `preflight` and the pre-push hook can read it.

    `--background` detaches (`start_new_session`) with output to `<git-dir>/`
    `bh-release-bump-gate.log` and drops a marker naming the tree, command and pid. It carries NO
    verdict —
    it exists only so `await` can tell "still running" from "died without recording one". The
    verdict is always the ledger's.

    `--if-needed` makes the verb IDEMPOTENT — `clean_checkout(reuse=True)`, the same prove-or-skip
    every landing boundary already uses, so a fresh green verdict for this exact (tree, command)
    short-circuits the run and a miss pays the full gate. That is not a second lookup and not a
    weaker proof: a hit under a (tree, cmd_hash) key IS an exact tree match. It exists so "prove
    this tree if it is not already proven" is something you can deliberately ask for (`just
    attest`) instead of only ever getting it as a side effect of a land-time `bh work merge`.
    The default stays OFF, because the verb's designed job — attesting a just-written bump tree —
    has no verdict to reuse and must never look as though it did."""
    entry, cmd, refusal = _resolve(hive, gate)
    if refusal:
        typer.echo(f"{refusal} — cannot attest", err=True)
        raise typer.Exit(REFUSED)
    main = registry.hive_dir(entry)
    # `--verify <rev>^{commit}`, not a bare rev-parse: a bare one ECHOES BACK any 40-hex string
    # unchanged with rc 0, so a typo'd sha would be "resolved", fail its checkout, and record a
    # red verdict under a key naming no content at all. Attesting is a WRITE — it must know the
    # object exists before it claims to have tested it.
    res = subprocess.run(
        ["git", "-C", str(main), "rev-parse", "--verify", "-q", f"{rev}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    sha = (res.stdout or "").strip()
    if res.returncode != 0 or not sha:
        typer.echo(f"✗ cannot resolve {rev!r} to a commit in {main} — nothing to attest", err=True)
        raise typer.Exit(REFUSED)

    from . import validation_bypass

    cfg = config.load()
    if validation_bypass.enabled(cfg, entry):
        try:
            validation_bypass.record(
                cfg,
                entry,
                phase="push-main",
                command=cmd,
                sha=sha,
                tree=validation_ledger.tree_of(entry, sha),
                branch=rev,
            )
        except validation_bypass.BypassAuditError as exc:
            typer.echo(f"✗ {exc}", err=True)
            raise typer.Exit(REFUSED) from None
        raise typer.Exit(0)

    if not background:
        if if_needed and config.gate_model(cfg, entry) == "keys":
            from . import config_work_settings, selective_validation
            from .bootstrap.impact import attest_keys

            parent_result = subprocess.run(
                ["git", "-C", str(main), "rev-parse", f"{sha}^"],
                capture_output=True,
                text=True,
                check=False,
            )
            parent = parent_result.stdout.strip() if parent_result.returncode == 0 else ""
            selective = selective_validation.configured(cfg, entry)
            keys = attest_keys(config_work_settings.attest_config(cfg, entry))
            release_receipt = (
                _release_metadata_receipt(entry, main, parent, sha, keys) if parent else None
            )
            if release_receipt and not selective_validation.attested_green(
                entry, cfg, parent, "release"
            ):
                # Trust ADR Amendment RX, RX.5: when the config accepts `release-exact` the
                # preflight may have passed R on a remote key, so this refusal would always fire.
                # The relaxation is a config read and nothing else: no attestation, route ledger
                # entry or `release-exact` verdict is read and no candidate is passed.  It never
                # weakens B's proof: a key with no local source at R just runs here, on B.
                if not selective_validation.release_exact_accepted(cfg, entry):
                    typer.echo(
                        "✗ release metadata bump parent has no green release profile — refusing "
                        "carry-forward",
                        err=True,
                    )
                    raise typer.Exit(REFUSED)
                typer.echo(
                    "· release-exact is accepted for this hive: the bump parent has no local "
                    "green release profile, so every key without a local source there runs on "
                    "this tree (trust ADR Amendment RX, RX.5)"
                )
            from .validation_key_runner import CheckoutKeyRunner

            rc = selective_validation.run(
                entry,
                cfg,
                base_rev=parent or sha,
                head_rev=sha,
                phase="release",
                legacy_cmd=cmd,
                runner=CheckoutKeyRunner(worktree, entry, sha, reuse=True),
                # A release tree is on the integration branch: the ``finish`` column.
                target_ref=config.integration_branch(cfg, entry),
                receipt_override=release_receipt,
            )
            if (
                rc == 0
                and selective
                and selective_validation.attested_green(entry, cfg, sha, "release")
            ):
                # A subset proves this release policy, never the legacy full-gate command.
                required = selective_validation.required_keys(entry, cfg, "release")
                if {key.name for key in required} == {key.name for key in keys}:
                    validation_ledger.record(entry, sha, cmd, 0)
            elif rc == 0 and selective:
                typer.echo(
                    "✗ selective policy passed, but not every required key is green — "
                    "the full gate was not attested",
                    err=True,
                )
                rc = REFUSED
        else:
            # Legacy rollback keeps exact-tree aggregate proof and never asks the keys predicate.
            rc = worktree.clean_checkout(entry, sha, cmd, reuse=if_needed)
        typer.echo(
            f"{'✓ attested green' if rc == 0 else f'✗ RED (exit {rc}) — recorded, not attested'}"
            f": {sha[:12]} under {cmd!r}",
            err=rc != 0,
        )
        raise typer.Exit(0 if rc == 0 else REFUSED)

    # `sys.argv[0]` rather than a hardcoded name: the child must be the SAME bh the operator just
    # invoked. In this repo that is often `uv run bh` from source, where the installed binary lags
    # the tree — spawning `bh` by name there would gate with different code than it was asked to.
    argv0 = sys.argv[0] or config.BINARY_ALIAS
    cmdline = [argv0, "release", "attest", sha, "--gate", cmd, "--hive", str(entry["prefix"])]
    _fire_background(entry, main, sha, cmd, cmdline)


def _fire_background(entry, main: Path, sha: str, cmd: str, cmdline: list[str]) -> None:
    """Start ``cmdline`` -- a ``release attest`` of ``sha`` -- detached, with its log and the
    bump-gate marker ``await`` reads; raise ``typer.Exit(REFUSED)`` when it cannot be tracked.
    ``attest --background``'s child (today's legacy full gate) and the bump tree's keys-path
    child under ``release-exact`` (trust ADR Amendment RX, RX.5) both start here."""
    marker = _marker_path(entry)
    tree = validation_ledger.tree_of(entry, sha)
    log = _gate_log_path(entry, tree)
    # This is the write seam.  Resolvers above remain read-only for preview and
    # recovery; only firing a background gate creates the two private roots.
    if (
        marker is None
        or log is None
        or private_paths.ensure_git_private_root(main) is None
        or private_paths.ensure_repo_private_root(main) is None
    ):
        typer.echo(
            f"✗ {main} has no usable private release roots — nowhere to track a background gate.\n"
            "  Run "
            f"`{config.BINARY_ALIAS} release attest` in the foreground instead.",
            err=True,
        )
        raise typer.Exit(REFUSED)
    from . import host

    try:
        log.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        typer.echo(f"✗ cannot create background gate log at {log}", err=True)
        raise typer.Exit(REFUSED) from exc
    with open(log, "wb") as fh, open(os.devnull, "rb") as devnull:
        proc = subprocess.Popen(
            cmdline, cwd=str(main), stdin=devnull, stdout=fh, stderr=fh, start_new_session=True
        )
    if not _write_atomic(
        marker,
        json.dumps(
            {
                "tree": tree,
                "cmd": cmd,
                "sha": sha,
                "pid": proc.pid,
                "host": host.host_id(),
                "log": str(log),
                "started": time.time(),
            }
        )
        + "\n",
    ):
        # A process without the ownership marker is unsafe: await/recover could
        # not discover it.  Best-effort terminate it and refuse rather than make
        # an untracked gate look like no gate was ever fired.
        try:
            proc.terminate()
        except OSError:
            pass
        typer.echo(f"✗ cannot atomically record background gate ownership at {marker}", err=True)
        raise typer.Exit(REFUSED)
    typer.echo(
        f"→ gating {sha[:12]} in the background under {cmd!r} (pid {proc.pid})\n"
        f"  log: {log}\n"
        f"  the push must not go out until this lands: `{config.BINARY_ALIAS} release await`"
    )


#: ``bump_tree_gate``: the RX path did not take over the bump tree's gate, so `just bump` runs
#: today's foreground ``bh release attest --if-needed`` (any other non-zero exit does the same).
BUMP_GATE_NOT_TAKEN = 4


def attest_remote(
    rev: str = "HEAD",
    hive: str = "",
    gate: str = "",
    *,
    local: bool = True,
    monotonic: Callable[[], float] | None = None,
    run_id: int | None = None,
) -> int:
    """Prove the integration branch's tip R with a ``release-exact`` run (trust ADR Amendment RX,
    RX.3): ``just remote-attest`` through ``scripts/release_attest_remote.py``.

    A script and not a ``bh release attest --remote`` flag for now: a new flag changes the
    published operation catalog and the Typer tree dump (a wire release), which this change does
    not cut.  It runs this tree's own code.

    Refused, with nothing dispatched, unless the hive is on the keys gate model, ``release-exact``
    is in the ``shadow_at`` or ``accept_at`` of a routed ``gh-actions`` entry with ``dispatch:
    main-with-input`` (:func:`selective_validation.release_exact_configured`), the emergency
    validation bypass is off, and REV resolves to the integration branch's tip.  Then:

    * **remote**: every release key goes out for R under R's release label
      (:func:`selective_validation.dispatch_release`), ``gate`` or ``shadow`` by the config, and
      the gate runs are waited on; only an ``Accepted`` key is written, to the attested store;
    * **local** (unless ``local`` is false, or a background bump gate of this very tree is still
      running and already covers it): every release key still without a proof is reused,
      carried or run locally from a clean checkout of R (a key accepted remotely is reused from
      its attestation, never run and never written locally).

    Never writes ``runs/``, ``verdicts/`` or ``carried/`` for a remote result, never records the
    legacy full-gate verdict and never prints the local "attested green" line.  Exit 0 when every
    release key of R now has a proof the preflight can read (a local verdict, or a remote
    acceptance), else 1.

    ``monotonic`` is the injected clock of the two timing lines (default: the real one, looked up
    at call time): how long the remote half and the closing proof read took, so the release log
    shows where B's run spends the time after GitHub's run ends (bh-34saje).

    **Left runs (bh-1ny163).**  A gate run still in GitHub's queue past its entry's
    ``queue_timeout`` is left running and recorded beside R's run log (:data:`LEFT_RUNS_SUFFIX`).
    When R has recorded left runs, the remote half re-observes them by run id
    (:func:`selective_validation.reobserve_release`: a complete run's keys are accepted as from
    a dispatched one) INSTEAD of dispatching a new run; ``run_id`` re-observes only that
    recorded run, and is refused when R records no such run."""
    from . import selective_validation, validation_bypass
    from .modules.work.domain.landing_boundary import release_label

    entry, cmd, refusal = _resolve(hive, gate)
    if refusal:
        typer.echo(f"{refusal} — nothing dispatched", err=True)
        return REFUSED
    main = registry.hive_dir(entry)
    sha = _commit_of(main, rev)
    if not sha:
        typer.echo(f"✗ cannot resolve {rev!r} to a commit in {main} — nothing dispatched", err=True)
        return REFUSED
    cfg = config.load()
    if not (
        config.gate_model(cfg, entry) == "keys" and selective_validation.configured(cfg, entry)
    ):
        typer.echo(
            "✗ release-exact needs work.gate.model: keys and an attest catalog — nothing "
            "dispatched",
            err=True,
        )
        return REFUSED
    if not selective_validation.release_exact_configured(cfg, entry):
        typer.echo(
            "✗ release-exact is in no routed gh-actions (dispatch: main-with-input) entry's "
            "shadow_at or accept_at — nothing dispatched (trust ADR Amendment RX, RX.3)",
            err=True,
        )
        return REFUSED
    if validation_bypass.enabled(cfg, entry):
        typer.echo("✗ the emergency validation bypass is on — nothing dispatched", err=True)
        return REFUSED
    branch, tip = _integration_tip(cfg, entry, main)
    if sha != tip:
        typer.echo(
            f"✗ {sha[:12]} is not the tip of {branch or 'the integration branch'} "
            f"({tip[:12] or 'unreadable'}): a release-exact run is only ever for the tip (R1) — "
            "nothing dispatched",
            err=True,
        )
        return REFUSED
    label = release_label(sha)
    left = _left_runs(main, sha)
    if run_id is not None:
        left = [run for run in left if run.get("run_id") == run_id]
        if not left:
            typer.echo(
                f"✗ release-exact: R {sha[:12]} records no left run {run_id} — nothing "
                "dispatched or re-observed",
                err=True,
            )
            return REFUSED
    typer.echo(f"→ release-exact: R {sha[:12]} ({label}) — every release key, remote first")
    now = monotonic or time.monotonic
    started = now()
    if left:
        dispatched = _reobserve_left(entry, cfg, main, sha, left)
    else:
        dispatched = selective_validation.dispatch_release(
            entry, cfg, commit=sha, repo_path=str(main)
        )
        if not dispatched.refused:
            _record_left_runs(main, sha, dispatched.left)
    typer.echo(f"  · remote half (dispatch, wait, ingest): {now() - started:.1f}s")
    if dispatched.refused:
        typer.echo(f"✗ release-exact: {dispatched.refused} — nothing dispatched", err=True)
        return REFUSED
    for ref in dispatched.sent:
        typer.echo(f"  · sent {ref}")
    if not dispatched.sent and not left:
        typer.echo("  · no remote entry took any key: nothing was sent")
    accepted = sorted(dispatched.accepted)
    typer.echo(
        f"· release-exact: {len(accepted)} of {len(dispatched.keys)} release key(s) attested "
        f"remotely for R {sha[:12]}: {', '.join(accepted) or 'none'}"
    )
    rc = 0
    if not local:
        typer.echo("· the local half is skipped: this run is remote evidence only")
    elif _covered_in_background(entry, sha):
        typer.echo(
            f"· a background gate of this tree is still running: it covers every key without a "
            f"proof (`{config.BINARY_ALIAS} release await`)"
        )
    else:
        rc = _attest_remote_local(entry, cfg, cmd, main, sha, label)
    read = now()
    need = _release_keys_needing_local(entry, cfg, sha, dispatched.accepted)
    typer.echo(f"  · proof read of R's release keys: {now() - read:.1f}s")
    if need:
        typer.echo(
            f"✗ release-exact: still need local evidence for R {sha[:12]}: {', '.join(need)}",
            err=True,
        )
        return REFUSED
    if rc != 0:
        typer.echo(f"✗ release-exact: the local half ended {rc}", err=True)
        return REFUSED
    typer.echo(
        f"✓ release-exact: every release key of R {sha[:12]} has a proof "
        f"({len(accepted)} remote, {len(dispatched.keys) - len(accepted)} local)"
    )
    return 0


def _covered_in_background(entry, sha: str) -> bool:
    """Is a background bump gate of ``sha``'s tree still running (or of unknown liveness)?"""
    marker, _tree = _marker_for_tree(entry, sha)
    return marker is not None and _still_running(marker) is not False


def _attest_remote_local(entry, cfg, cmd: str, main: Path, sha: str, label: str) -> int:
    """``attest_remote``'s local half: the release profile on R from a clean checkout, never
    routed (the remote half already went out).  With the config accepting ``release-exact`` a
    key accepted remotely is reused from its re-verified attestation and runs nowhere."""
    from . import selective_validation
    from .validation_key_runner import CheckoutKeyRunner

    parent = _commit_of(main, f"{sha}^")
    accepted = selective_validation.release_exact_accepted(cfg, entry)
    return selective_validation.run(
        entry,
        cfg,
        base_rev=parent or sha,
        head_rev=sha,
        phase="release",
        legacy_cmd=cmd,
        runner=CheckoutKeyRunner(worktree, entry, sha, reuse=True),
        target_ref=config.integration_branch(cfg, entry),
        bead=label,
        routed=False,
        **({"release_commit": sha} if accepted else {}),
    )


def _release_keys_needing_local(entry, cfg, sha: str, accepted) -> list[str]:
    """The release keys of ``sha``'s tree with no proof: no qualifying local verdict and not
    accepted remotely, or a local current red (which outvotes any remote green).

    One manifest-cache scope for the whole read, as :func:`_release_push_read` (bh-34saje): B's
    background run ends on this read, and ``just release`` waits for that end."""
    from . import selective_validation, validation_records

    tree = validation_ledger.tree_of(entry, sha)
    keys = selective_validation.required_keys(entry, cfg, "release")
    with validation_records.manifest_cache():
        verdicts = validation_ledger.key_verdicts(entry, tree, keys, cfg=cfg)
    states = validation_ledger.KeyVerdictState
    need: list[str] = []
    for key in keys:
        verdict = verdicts.get(key.name)
        if verdict is None:
            need.append(key.name)
        elif verdict.state == states.CARRIED:
            continue
        elif verdict.state == states.CURRENT:
            if not validation_ledger.is_qualifying_green(verdict.record or {}):
                need.append(key.name)
        elif key.name not in accepted:
            need.append(key.name)
    return sorted(need)


def bump_tree_gate(
    hive: str = "",
    gate: str = "",
    *,
    remote_argv: list[str] | None = None,
    lane_argv: list[str] | None = None,
) -> int:
    """`just bump`'s gate of the bump tree B (trust ADR Amendment RX, RX.5 and RX.7), through
    ``scripts/release_bump_gate.py``; B is the tip ``cz bump`` just wrote.

    * ``release-exact`` configured nowhere (the default): nothing is read past the config,
      nothing is printed, and :data:`BUMP_GATE_NOT_TAKEN` -- `just bump` runs today's foreground
      ``bh release attest --if-needed``, byte for byte.
    * Configured (``shadow_at`` or ``accept_at``): B's own ``release-exact`` run is fired in the
      background (``remote_argv`` plus B and ``--no-local``; RX.7, a second run, never a carry),
      logged under the repo-private release root, with no marker: under step 1 it counts for
      nothing, it is shadow evidence paired with B's local gate.
    * Accepted (RX.5): B's local gate moves to the background, as a keys-path ``attest
      --if-needed`` child of this tree's code with the release-metadata receipt and the relaxed
      bump-parent check, tracked by today's marker so ``bh release await`` (and so `just
      release`) waits on it.  This is NEW behaviour: today's ``attest --background`` child runs the
      legacy full gate and carries nothing.  0 once it is fired.
    * Step 2 on (RX.6, :func:`selective_validation.release_push_accepted`, its own switch): B's
      own ``release-exact`` run is the proof the release push reads, so B's local gate is NOT
      run now -- that is the local release hour the step removes.  ``just release`` waits for
      the run, then runs locally, before the push, only the release keys it does not prove
      (:func:`release_push_prepare`).  0 once the run is started; if it cannot start, step 1's
      accepted path above runs instead.

    Before B's ``release-exact`` run is fired, this frame's release lane is taken for B
    (bh-7yqvzp, :func:`_lane_take`; ``lane_argv`` starts its keeper, ``release.lane`` on): the
    frame's other remote dispatches wait until the release push ends.  If no run of B starts,
    the lane is ended at once.

    Anything that cannot be started falls back to :data:`BUMP_GATE_NOT_TAKEN` (today's
    foreground gate), which is always safe."""
    from . import selective_validation

    entry, cmd, refusal = _resolve(hive, gate)
    if refusal:
        return BUMP_GATE_NOT_TAKEN  # today's line resolves it again and refuses loudly
    cfg = config.load()
    if not (
        config.gate_model(cfg, entry) == "keys"
        and selective_validation.configured(cfg, entry)
        and selective_validation.release_exact_configured(cfg, entry)
    ):
        return BUMP_GATE_NOT_TAKEN
    main = registry.hive_dir(entry)
    sha = _commit_of(main, "HEAD")
    branch, tip = _integration_tip(cfg, entry, main)
    if not sha or sha != tip:
        typer.echo(
            f"· release-exact: HEAD is not the tip of {branch or 'the integration branch'}; "
            "the bump tree's gate stays today's"
        )
        return BUMP_GATE_NOT_TAKEN
    remote = [*remote_argv, sha, "--no-local", "--hive", entry["prefix"]] if remote_argv else None
    lane = remote is not None and lane_argv is not None and _lane_take(main, sha, lane_argv)
    if remote is not None and selective_validation.release_push_accepted(cfg, entry):
        if _fire_remote(entry, main, sha, remote, step2=True):
            typer.echo(
                "· release-exact step 2 (RX.6): B's local gate does not run now; `just release` "
                "reads B's release-exact run and runs locally, before the push, only the keys "
                "it does not prove"
            )
            return 0
        typer.echo("· release-exact step 2: B's remote run did not start; B's gate is step 1's")
        remote = None
    taken = False
    if selective_validation.release_exact_accepted(cfg, entry):
        child = [sys.executable, "-m", "beadhive", "release", "attest", sha, "--if-needed"]
        child += ["--gate", cmd, "--hive", str(entry["prefix"])]
        try:
            _fire_background(entry, main, sha, cmd, child)
            taken = True
        except typer.Exit:
            typer.echo("· release-exact: B's background gate did not start; running it here")
    fired = remote is not None and _fire_remote(entry, main, sha, remote)
    if lane and not fired:
        lane_end(sha, why="B's release-exact run did not start")
    return 0 if taken else BUMP_GATE_NOT_TAKEN


# ---- the local confirm before the push (bh-wzlj6i) -----------------------------------------


def _local_confirm_refused(why: str) -> int:
    typer.echo(f"✗ release local confirm: {why} — NOTHING WAS PUSHED", err=True)
    return REFUSED


def _local_confirm_tip(cfg, entry, main: Path, tag: str) -> tuple[str, str]:
    """``(B, "")`` when ``tag`` names the integration branch's tip B, else ``("", why)``: the
    push takes the branch's tip, so the keys must have run on exactly that."""
    branch, tip = _integration_tip(cfg, entry, main)
    sha = _commit_of(main, f"refs/tags/{tag}")
    if not sha:
        return "", f"tag {tag!r} does not name a commit"
    if sha != tip:
        return "", (
            f"tag {tag} ({sha[:12]}) is not the tip of {branch or 'the integration branch'} "
            f"({tip[:12]}): the keys would not be proven on what is pushed"
        )
    return sha, ""


def release_local_confirm_recheck(tag: str, hive: str = "") -> int:
    """The confirm's read on the push line (bh-wzlj6i): ``tag`` still names the integration
    branch's tip and every listed key is still green on it.  Runs no key; 0 with nothing
    printed when it holds, or when ``release.local_confirm_keys`` is unset."""
    names = config.release_local_confirm_keys()
    if not names:
        return 0

    from . import config_work_settings, validation_bypass
    from .bootstrap.impact import attest_keys

    entry, _gate, refusal = _resolve(hive, "")
    if refusal:
        return _local_confirm_refused(refusal)
    cfg = config.load()
    if validation_bypass.enabled(cfg, entry):
        return 0
    sha, why = _local_confirm_tip(cfg, entry, registry.hive_dir(entry), tag)
    if why:
        return _local_confirm_refused(why)
    keys = attest_keys(config_work_settings.attest_config(cfg, entry))
    catalog = {key.name: key.cmd for key in keys if not key.is_disabled()}
    missing = [
        name
        for name in names
        if name not in catalog
        or validation_ledger.green_verdict(entry, sha, catalog[name], cfg=cfg) is None
    ]
    if missing:
        return _local_confirm_refused(f"B {sha[:12]} has no local green for {', '.join(missing)}")
    return 0


def release_local_confirm(tag: str, hive: str = "") -> int:
    """``just release``'s optional confirm (trust ADR Amendment PE, PE.6), before the push,
    through ``scripts/release_local_confirm.py``: the host's ``release.local_confirm_keys``
    hold a local green for the release commit B, the commit ``tag`` names, or the release is
    refused (:data:`REFUSED`).  0 with nothing printed when the key is unset.

    A local green of the same tree and command is reused; every other key executes here from a
    clean checkout, never carried and never remote.  They run as one gate group (side by side
    under engine ``local``).  Under release-exact step 2 the group also takes the local-only
    release keys ``prepare`` would otherwise run after it, so the release has one local suite,
    not two; ``prepare`` then reuses them."""
    names = config.release_local_confirm_keys()
    if not names:
        return 0

    from . import config_work_settings, selective_validation, validation_bypass
    from .bootstrap.impact import attest_keys
    from .modules.work.application import host_quiesce
    from .modules.work.domain.landing_boundary import release_label
    from .validation_key_runner import CheckoutKeyRunner

    refused = _local_confirm_refused
    entry, _gate, refusal = _resolve(hive, "")
    if refusal:
        return refused(refusal)
    cfg = config.load()
    main = registry.hive_dir(entry)
    if validation_bypass.enabled(cfg, entry):
        typer.echo("· release local confirm: the validation bypass is on; nothing is run")
        return 0
    sha, why = _local_confirm_tip(cfg, entry, main, tag)
    if why:
        return refused(why)
    if not (
        config.gate_model(cfg, entry) == "keys" and selective_validation.configured(cfg, entry)
    ):
        return refused("release.local_confirm_keys needs a hive on attest keys")
    attest = attest_keys(config_work_settings.attest_config(cfg, entry))
    catalog = {key.name: key for key in attest if not key.is_disabled()}
    if unknown := [name for name in names if name not in catalog]:
        return refused(f"not an enabled attest key: {', '.join(unknown)}")

    wanted = list(names)
    if _release_push_on(cfg, entry):
        parent = _commit_of(main, f"{sha}^")
        receipt = _release_metadata_receipt(entry, main, parent, sha, attest) if parent else None
        wanted += [
            name
            for name in _release_push_local_only(entry, cfg)
            # one the release receipt marks unaffected is left to ``prepare``, which carries it
            if name in catalog
            and name not in wanted
            and not (receipt and receipt.is_unaffected(name))
        ]

    def green(name: str) -> bool:
        cmd = catalog[name].cmd
        return validation_ledger.green_verdict(entry, sha, cmd, cfg=cfg) is not None

    pending = [name for name in wanted if not green(name)]
    if reused := [name for name in wanted if name not in pending]:
        typer.echo(f"· release local confirm: already green on {sha[:12]}: {', '.join(reused)}")
    ended: dict[str, int] = {}
    if pending:
        if quiet := host_quiesce.check("the release local confirm"):
            return refused(f"{', '.join(pending)} not run\n{quiet}")
        typer.echo(
            f"→ release local confirm: running {', '.join(pending)} on B {sha[:12]} ({tag}), "
            "on this host, before the push"
        )
        runner = CheckoutKeyRunner(
            worktree, entry, sha, cfg=cfg, reuse=True, phase="release", bead=release_label(sha)
        )
        left = [catalog[name] for name in pending]
        try:
            engine = selective_validation._side_by_side_engine(runner, cfg, entry)
            if engine is not None and len(left) > 1:
                result = selective_validation._run_side_by_side(
                    engine,
                    runner,
                    left,
                    {},
                    entry=entry,
                    cfg=cfg,
                    fail_fast=False,
                    on_result=lambda name, rc, _wall: ended.__setitem__(name, rc),
                )
                left = [key for key in left if key.name in result.fallback]
            for key in left:
                ended[key.name] = runner(key.cmd)
                if ended[key.name] != 0:
                    break
        except typer.Exit as exc:  # refused before it ran: the memory or disk floor
            return refused(f"{', '.join(pending)} could not run (exit {exc.exit_code})")
    if missing := [name for name in wanted if not green(name)]:
        said = ", ".join(
            f"{name} (exit {ended[name]})" if ended.get(name) else f"{name} (no green result)"
            for name in missing
        )
        return refused(f"B {sha[:12]} is not green on this host: {said}")
    if (why := _local_confirm_tip(cfg, entry, main, tag)[1]) != "":  # moved during the runs
        return refused(why)
    typer.echo(f"✓ release local confirm: {', '.join(wanted)} green on {sha[:12]}")
    return 0


def release_local_confirm_abandoned(tag: str, hive: str = "") -> None:
    """A confirm that refused, or was interrupted, stops the release before the push line's own
    trap exists, so end B's release lane here."""
    try:
        entry, _gate, refusal = _resolve(hive, "")
        sha = "" if refusal else _commit_of(registry.hive_dir(entry), f"refs/tags/{tag}")
    except Exception:  # noqa: BLE001 -- an unresolved B ends whichever release holds the lane
        sha = ""
    lane_end(sha or None, why="the release local confirm refused (nothing was pushed)")


# ---- the release lane (bh-7yqvzp) ---------------------------------------------------------
#
# From `just bump`'s dispatch of B's release-exact run until the release push ends, this frame's
# other remote dispatches wait (selective_validation's admission, the routing executor's
# `admit_release`).  The lane's owner is a small keeper process (scripts/release_lane.py keep),
# so the lane outlives `just bump` and is stale -- cleared, with a message -- once the keeper is
# gone.  The push ends it (the `just release` recipe's trap), as do a refused release push,
# `bh release recover --apply` and `scripts/release_lane.py end` (abandon).

#: The keeper's log, beside B's release-exact run log.
LANE_LOG_SUFFIX = ".lane.log"


def _lane_take(main: Path, sha: str, lane_argv: Sequence[str]) -> bool:
    """Take this frame's release lane for B (``sha``): start its keeper (``lane_argv`` plus
    ``keep`` and B) detached, and write the lane with the keeper as its owner.  ``False`` with
    nothing taken when ``release.lane`` is off, or the keeper cannot be started (B's run is
    then fired as before: the lane only ever orders other dispatches behind it)."""
    from . import selective_validation

    try:
        lane = selective_validation.release_lane()
    except Exception as exc:  # noqa: BLE001 -- the lane is an optimisation, never a gate
        typer.echo(f"· release lane: not taken ({type(exc).__name__})")
        return False
    if lane is None:
        return False
    from . import host

    with contextlib.suppress(Exception):  # the host only labels the lane; it holds nothing
        lane.host = host.host_id()
    log = _remote_run_path(main, sha, LANE_LOG_SUFFIX)
    try:
        if log is None or private_paths.ensure_repo_private_root(main) is None:
            raise OSError("no repo-private release root")
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "wb") as fh, open(os.devnull, "rb") as devnull:
            proc = subprocess.Popen(
                [*(str(part) for part in lane_argv), "keep", sha],
                cwd=str(main),
                stdin=devnull,
                stdout=fh,
                stderr=fh,
                start_new_session=True,
            )
        lane.acquire(sha, owner=proc.pid)
    except OSError as exc:
        typer.echo(f"· release lane: not taken ({type(exc).__name__})")
        return False
    typer.echo(
        f"→ release lane held for B {sha[:12]} (keeper pid {proc.pid}): this frame's other "
        "remote validation dispatches wait until the release push ends\n"
        f"  log: {log}\n"
        "  abandon it with `scripts/release_lane.py end` (or `bh release recover --apply`)"
    )
    return True


def lane_end(sha: str | None, *, why: str) -> bool:
    """End this frame's release lane when it is B's (``sha``; ``None``: whichever release holds
    it): the keeper exits on its next poll and the waiting dispatches go, in order.  Read
    whatever ``release.lane`` says now, so a lane taken while it was on is still ended.  Never
    raises; ``True`` when a lane was ended."""
    from . import selective_validation

    try:
        lane = selective_validation.release_lane(enabled_only=False)
        return lane is not None and lane.release(sha, why=why) is not None
    except Exception as exc:  # noqa: BLE001 -- ending the lane never fails the release
        typer.echo(f"· release lane: could not be ended ({type(exc).__name__})", err=True)
        return False


def lane_keep(sha: str) -> str:
    """The keeper (``scripts/release_lane.py keep``): own the lane for B until it is ended, or
    for at most ``release.lane_max_hold_seconds``.  It adopts only the marker
    :func:`_lane_take` writes naming it, and never writes one: a lane ended before the keeper
    started stays ended.  Returns why it stopped."""
    from . import selective_validation

    lane = selective_validation.release_lane(enabled_only=False)
    assert lane is not None
    return lane.keep(sha)


def _remote_run_path(main: Path, sha: str, suffix: str) -> Path | None:
    """B's ``release-exact`` run's log (``.log``) or run record (``.json``), by release label."""
    from .modules.work.domain.landing_boundary import release_label

    return private_paths.repo_private_path(
        main, "release", "release-exact", f"{release_label(sha)}{suffix}"
    )


#: Beside R's run log: R's ``release-exact`` gate runs left in GitHub's queue (bh-1ny163), each
#: with its run id and route-ledger entry, so a later ``just release`` or ``just remote-attest``
#: re-observes them by run id.  It holds no verdict; a re-observed run is dropped from it.
LEFT_RUNS_SUFFIX = ".left.json"


def _left_runs(main: Path, sha: str) -> list[dict]:
    """R's recorded left runs (``[]`` when none, or the record is unreadable or another R's)."""
    record = _read_json(_remote_run_path(main, sha, LEFT_RUNS_SUFFIX))
    runs = record.get("runs") if record.get("sha") == sha else None
    return [run for run in runs if isinstance(run, dict)] if isinstance(runs, list) else []


def _record_left_runs(main: Path, sha: str, runs: Sequence[Mapping]) -> None:
    """Keep ``runs`` as R's left runs (none: the record is removed), saying how to re-observe
    each.  Best effort: a record that cannot be written is reported, never fatal."""
    path = _remote_run_path(main, sha, LEFT_RUNS_SUFFIX)
    if path is None:
        return
    if not runs:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
        return
    payload = json.dumps({"sha": sha, "runs": list(runs)}, sort_keys=True) + "\n"
    ids = ", ".join(str(run.get("run_id")) for run in runs)
    if not _write_atomic(path, payload):
        typer.echo(f"  ! release-exact: run(s) {ids} left queued could not be recorded", err=True)
        return
    typer.echo(
        f"· release-exact: run(s) {ids} left queued on GitHub, recorded for R {sha[:12]}: "
        "`just release` re-observes them, as does `scripts/release_attest_remote.py "
        "--run-id <id>`"
    )


def _reobserve_left(entry, cfg, main: Path, sha: str, runs: Sequence[Mapping]):
    """Re-observe ``runs`` (R's left runs) by run id, keep whatever is still not complete, and
    return the :class:`~.selective_validation.ReleaseDispatch` (bh-1ny163)."""
    from . import selective_validation

    ids = ", ".join(str(run.get("run_id")) for run in runs)
    typer.echo(f"· release-exact: re-observing run(s) {ids} of R {sha[:12]} by run id")
    found = selective_validation.reobserve_release(
        entry, cfg, commit=sha, runs=runs, repo_path=str(main)
    )
    if found.refused:
        typer.echo(f"  ! release-exact: re-observe refused: {found.refused}", err=True)
        return found
    kept = [run for run in _left_runs(main, sha) if run not in runs]
    _record_left_runs(main, sha, [*kept, *found.left])
    accepted = sorted(found.accepted)
    typer.echo(
        f"· release-exact: {len(accepted)} release key(s) accepted from the re-observed "
        f"run(s): {', '.join(accepted) or 'none'}"
    )
    return found


def _fire_remote(entry, main: Path, sha: str, argv: list[str], *, step2: bool = False) -> bool:
    """Start B's ``release-exact`` run detached (RX.7), logged, with no marker: advisory, so a
    failure to start is reported and changes nothing else.  True once it is started.

    Beside the log goes a run record (pid, host, commit) that holds no verdict: only
    :func:`release_push_prepare` reads it, to wait for the run under step 2 (RX.6).  Under step 1
    nothing reads it."""
    from . import host
    from .modules.work.domain.landing_boundary import release_label

    label = release_label(sha)
    log = _remote_run_path(main, sha, ".log")
    record = _remote_run_path(main, sha, ".json")
    try:
        if log is None or private_paths.ensure_repo_private_root(main) is None:
            raise OSError("no repo-private release root")
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "wb") as fh, open(os.devnull, "rb") as devnull:
            proc = subprocess.Popen(
                [str(part) for part in argv],
                cwd=str(main),
                stdin=devnull,
                stdout=fh,
                stderr=fh,
                start_new_session=True,
            )
    except OSError as exc:
        typer.echo(f"· release-exact: B's remote run did not start ({type(exc).__name__})")
        return False
    if record is not None:
        _write_atomic(
            record,
            json.dumps(
                {"sha": sha, "pid": proc.pid, "host": host.host_id(), "log": str(log)},
                sort_keys=True,
            )
            + "\n",
        )
    role = (
        "the proof the release push reads (RX.6)"
        if step2
        else "remote evidence only, paired with B's local gate (RX.7)"
    )
    typer.echo(
        f"→ release-exact run of B {sha[:12]} ({label}) in the background (pid {proc.pid}); "
        f"{role}\n  log: {log}"
    )
    return True


# ---- step 2 (trust ADR Amendment RX, RX.6): the release push reads release-exact for B ---------

#: ``release_push_prepare`` / ``release_push_hook``: step 2 is off, or this is not its push, so
#: today's local push gate runs, byte for byte (``just release`` goes on to push; the hook falls
#: through to ``bh hive hook push-main``).  Every other non-zero exit but
#: :data:`RELEASE_PUSH_REFUSED` means the same.
RELEASE_PUSH_NOT_TAKEN = 4
#: ``release_push_prepare``: step 2 is on and a release key of B is still without proof after
#: its local run (a local red, say).  ``just release`` stops; nothing has left the machine.
RELEASE_PUSH_REFUSED = 5
#: The release-transaction record that arms the pre-push hook for ONE push, of B with its tag.
#: It holds no verdict and no remote result: the hook re-reads every proof at the push.
RELEASE_PUSH_RECORD = ("release", "release-push.json")
#: ``release_push_prepare``'s wait for B's run past the slowest entry's ``queue_timeout`` +
#: ``timeout`` (bh-8bqi9a): B's push, dispatch lookup, result fetch and attest around the run.
RELEASE_PUSH_WAIT_MARGIN = 600.0
#: Its wait when no entry step 2 reads yields that bound (the landed fixed hour).
RELEASE_PUSH_WAIT_FALLBACK = 3600.0


def _release_push_wait(cfg, entry) -> float:
    """How long ``prepare`` waits, at most, for B's ``release-exact`` run (bh-8bqi9a): the
    longest a gate run can keep step 2's entries waiting (``queue_timeout`` + ``timeout``,
    :func:`attested_validation.release_push_wait_seconds`) plus :data:`RELEASE_PUSH_WAIT_MARGIN`,
    so a run that queued up to its ``queue_timeout`` and then went green is still read by this
    release; :data:`RELEASE_PUSH_WAIT_FALLBACK` when that bound cannot be read."""
    from .bootstrap import attested_validation

    try:
        bound = attested_validation.release_push_wait_seconds(cfg, entry)
    except Exception:  # noqa: BLE001 -- an unreadable bound keeps the landed fixed wait
        bound = None
    return RELEASE_PUSH_WAIT_FALLBACK if bound is None else bound + RELEASE_PUSH_WAIT_MARGIN


def _release_push_on(cfg, entry) -> bool:
    """Step 2's switch for this hive (:func:`selective_validation.release_push_accepted`), on
    the keys model with an attest catalog only.  Off reads nothing past the config."""
    from . import selective_validation

    return (
        config.gate_model(cfg, entry) == "keys"
        and selective_validation.configured(cfg, entry)
        and selective_validation.release_push_accepted(cfg, entry)
    )


def _release_push_target(cfg, entry, main: Path, tag: str) -> tuple[str, str]:
    """``(B, "")`` when ``tag`` names the integration branch's tip B and the ``push-main``
    profile selects no key the ``release`` profile does not, else ``("", why)``.

    The second check keeps step 2 from narrowing the hook: the hook gates the ``push-main``
    profile, and step 2 reads the ``release`` profile (RX.6), so a ``push-main`` key outside it
    would be skipped; such a hive keeps today's push gate."""
    from . import selective_validation

    branch, tip = _integration_tip(cfg, entry, main)
    tagged = _commit_of(main, f"refs/tags/{tag}") if tag else ""
    if not tip or tagged != tip:
        return "", (
            f"· release push: tag {tag or '(none)'} does not name the tip of "
            f"{branch or 'the integration branch'}; the push gate stays local"
        )
    release_keys = {key.name for key in selective_validation.required_keys(entry, cfg, "release")}
    push_keys = {key.name for key in selective_validation.required_keys(entry, cfg, "push-main")}
    if not push_keys <= release_keys:
        return "", (
            "· release push: the push-main profile selects keys the release profile does not "
            f"({', '.join(sorted(push_keys - release_keys))}); the push gate stays local"
        )
    return tip, ""


def _release_push_read(entry, cfg, sha: str) -> tuple[bool, list[str], list[str]]:
    """B's release profile with the ``release-exact`` source (RX.6): the verdict, one line per
    key naming its proof, and the keys without one.  Every attestation is re-verified now (TTL,
    pins, allow-lists, ``accept_keys``); a local current red outvotes a remote green.

    Inside one manifest-cache scope (bh-34saje): each key's verdict lookup scans every retained
    run manifest, and B's 11 keys made 22 scans of ~21,500 manifests (~65 of the hook's 76 s in
    v0.54.0).  The scope parses each manifest once and re-reads any whose file identity changed,
    so the verdicts read are exactly the unscoped ones."""
    from . import selective_validation, validation_records

    sources: dict[str, tuple[bool, str]] = {}
    with validation_records.manifest_cache():
        ok = selective_validation.attested_green(
            entry, cfg, sha, "release", release_commit=sha, sources=sources
        )
    lines = [
        f"    {'✓' if good else '✗'} {name}: {text}"
        for name, (good, text) in sorted(sources.items())
    ]
    return ok, lines, sorted(name for name, (good, _text) in sources.items() if not good)


def _release_push_record(main: Path) -> Path | None:
    return private_paths.git_private_path(main, *RELEASE_PUSH_RECORD)


def _read_json(path: Path | None) -> dict:
    """A small JSON record as a dict; ``{}`` when absent, unreadable or not a regular file."""
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _await_remote_run(
    main: Path,
    sha: str,
    timeout: float,
    poll: float,
    *,
    monotonic: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> None:
    """Wait, at most ``timeout`` seconds, while B's background ``release-exact`` run (fired by
    ``just bump``) is still running.  Its end, its absence or the timeout all just move on: a
    key it did not prove runs locally.

    ``monotonic`` / ``sleep`` are the injected time provider (default: the real clock, looked up
    at call time); every deadline read and every poll wait goes through them."""
    now = monotonic or time.monotonic
    wait = sleep or time.sleep
    record = _read_json(_remote_run_path(main, sha, ".json"))
    if record.get("sha") != sha:
        return
    deadline = now() + timeout
    announced = False
    while _still_running(record) and now() < deadline:
        if not announced:
            typer.echo(
                f"· waiting for B's release-exact run (pid {record.get('pid')}): "
                f"{record.get('log')}"
            )
            announced = True
        wait(poll)


def _reobserve_before_read(entry, cfg, main: Path, sha: str) -> None:
    """``prepare``'s pick-up of B's left runs (bh-1ny163): when B's own release-exact run left a
    gate run in GitHub's queue, re-observe it by run id before the proof read, so a run that
    has completed since proves its keys instead of their local fallback.  Any failure only
    leaves those keys to the local run, as before."""
    runs = _left_runs(main, sha)
    if not runs:
        return
    try:
        _reobserve_left(entry, cfg, main, sha, runs)
    except Exception as exc:  # noqa: BLE001 -- the local fallback still proves every key
        typer.echo(f"  ! release-exact: re-observe failed ({type(exc).__name__})", err=True)


def _release_push_local_only(entry, cfg) -> tuple[str, ...]:
    """B's release keys its ``release-exact`` run can never prove (no entry step 2 reads both
    routes the key -- its ``accepts`` -- and accepts it -- ``accept_keys``), in catalog order.
    They need a local proof whatever B's run returns, so :func:`release_push_prepare` runs them
    while it waits.  ``()`` when step 2's entries or keys cannot be read: nothing runs before
    the wait, today's order."""
    from . import selective_validation
    from .bootstrap import attested_validation

    try:
        names = [key.name for key in selective_validation.required_keys(entry, cfg, "release")]
        remote = attested_validation.release_push_keys(cfg, entry, names)
    except Exception:  # noqa: BLE001 -- unreadable: today's order, every key after the wait
        return ()
    if remote is None:
        return ()
    return tuple(name for name in names if name not in remote)


def _release_push_local(
    entry, cfg, cmd: str, main: Path, sha: str, *, only: tuple[str, ...] | None = None
) -> int:
    """Step 2's local half on B, before the push: the release profile from a clean checkout,
    never routed.  A key accepted at ``release-exact`` for B is reused from its re-verified
    attestation and runs nowhere (never written locally); a key the release-metadata receipt
    marks unaffected carries from R where R has a local verdict; every other key runs here.
    ``only`` narrows the run to the keys it names (``None``: the whole release profile)."""
    from . import config_work_settings, selective_validation
    from .bootstrap.impact import attest_keys
    from .modules.work.domain.landing_boundary import release_label
    from .validation_key_runner import CheckoutKeyRunner

    parent = _commit_of(main, f"{sha}^")
    keys = attest_keys(config_work_settings.attest_config(cfg, entry))
    if only is not None:
        keys = tuple(key for key in keys if key.name in only)  # the receipt names the run's keys
    receipt = _release_metadata_receipt(entry, main, parent, sha, keys) if parent else None
    return selective_validation.run(
        entry,
        cfg,
        base_rev=parent or sha,
        head_rev=sha,
        phase="release",
        legacy_cmd=cmd,
        runner=CheckoutKeyRunner(worktree, entry, sha, reuse=True),
        target_ref=config.integration_branch(cfg, entry),
        receipt_override=receipt,
        bead=release_label(sha),
        routed=False,
        release_commit=sha,
        only_keys=only,
    )


def release_push_prepare(
    tag: str,
    hive: str = "",
    gate: str = "",
    *,
    timeout: float | None = None,
    poll: float = 2.0,
    monotonic: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    """``just release``'s step 2 (trust ADR Amendment RX, RX.6), before the push, through
    ``scripts/release_push_gate.py prepare``.

    Step 2 off (the default): :data:`RELEASE_PUSH_NOT_TAKEN`, with nothing printed and nothing
    read past the config, so the release pushes through today's local hook.  On, for the bump
    commit B the tag names (the integration branch's tip):

    1. run B's local-only release keys locally (:func:`_release_push_local_only`: those no
       entry step 2 reads routes and accepts), while B's own ``release-exact`` run (RX.7), fired
       by ``just bump``, is still going -- they need a local proof whatever it returns;
    2. wait for that run, for what is left of ``timeout`` (counted from the start, on the
       injected clock; ``None``: :func:`_release_push_wait`, the entries' ``queue_timeout`` +
       ``timeout`` plus a margin, bh-8bqi9a);
    3. read B's release profile: a key with no local verdict stands on an accepted
       ``release-exact`` attestation of B, re-verified now; a local red outvotes it;
    4. if a key has no proof (not accepted, red, advisory, expired or unverifiable), run the
       release profile on B locally for those keys (and nothing remote) -- a local-only key
       step 1 already ran is not run twice -- and read again;
    5. green: write the release-push record that arms the hook for this push, and exit 0.  Still
       unproven: :data:`RELEASE_PUSH_REFUSED`, and ``just release`` stops before the push.

    Remote results are never written to the local ledger; the record holds no verdict.  A
    validation bypass, a tag that is not on the tip or a ``push-main`` profile wider than the
    ``release`` profile is not step 2's push: today's gate runs."""
    from . import selective_validation, validation_bypass

    entry, cmd, refusal = _resolve(hive, gate)
    if refusal:
        return RELEASE_PUSH_NOT_TAKEN  # the hook resolves it again and runs the local gate
    cfg = config.load()
    if not _release_push_on(cfg, entry):
        return RELEASE_PUSH_NOT_TAKEN
    main = registry.hive_dir(entry)
    record = _release_push_record(main)
    try:
        if record is not None:
            record.unlink(missing_ok=True)  # a record is only ever this run's
    except OSError:
        record = None  # cannot be replaced: never armed, the push gate stays local
    if validation_bypass.enabled(cfg, entry):
        typer.echo("· release push: the validation bypass is on; the push gate stays today's")
        return RELEASE_PUSH_NOT_TAKEN
    sha, why = _release_push_target(cfg, entry, main, tag)
    if not sha:
        typer.echo(why)
        return RELEASE_PUSH_NOT_TAKEN
    typer.echo(
        f"→ release-exact step 2 (RX.6): B {sha[:12]} ({tag}) — accepted keys from B's own "
        "release-exact run, every other release key locally, before the push"
    )
    now = monotonic or time.monotonic
    started = now()
    rc, early = 0, _release_push_local_only(entry, cfg)
    if early and selective_validation.catalog_ok(entry, cfg, sha):
        typer.echo(
            f"· running B's local-only release keys ({', '.join(early)}) while B's "
            "release-exact run goes on"
        )
        rc = _release_push_local(entry, cfg, cmd, main, sha, only=early)
    else:
        early = ()  # nothing ran early: a drifted catalog runs today's way, after the wait
    waited = now()
    if timeout is None:
        timeout = _release_push_wait(cfg, entry)
    left = max(0.0, timeout - (waited - started))
    _await_remote_run(main, sha, left, poll, monotonic=monotonic, sleep=sleep)
    _reobserve_before_read(entry, cfg, main, sha)
    read = now()
    ok, lines, missing = _release_push_read(entry, cfg, sha)
    if not ok:
        again = tuple(name for name in missing if name not in early)
        if again or not missing or not early:
            typer.echo(
                f"· no proof yet for {', '.join(again) or 'the drift or always-run check'}: "
                "running B's release profile locally"
            )
            local = _release_push_local(
                entry, cfg, cmd, main, sha, only=again if early and again else None
            )
            rc = rc or local
            ok, lines, missing = _release_push_read(entry, cfg, sha)
    typer.echo("\n".join(lines))
    # Where the time went (bh-34saje): the tail after B's run ends is the wait's last poll plus
    # the read, so a release log alone shows it.  The injected clock, never the real one.
    done = now()
    typer.echo(
        f"· release push timing: local-only keys {waited - started:.1f}s, wait for B's run "
        f"{read - waited:.1f}s, proof read {done - read:.1f}s"
    )
    if not ok or rc != 0:
        why = (
            f"without proof: {', '.join(missing)}"
            if missing
            else (f"its local run ended {rc}" if rc else "the catalog drift or always-run check")
        )
        typer.echo(
            f"✗ release push: B {sha[:12]} is not proven ({why}) — NOTHING WAS PUSHED.\n"
            "  The bump is still local and fully reversible: "
            f"{config.BINARY_ALIAS} release recover",
            err=True,
        )
        lane_end(sha, why="the release push was refused (nothing was pushed)")
        return RELEASE_PUSH_REFUSED
    from . import host

    tree = validation_ledger.tree_of(entry, sha)
    payload = {"sha": sha, "tree": tree, "tag": tag, "host": host.host_id(), "at": time.time()}
    if (
        record is None
        or private_paths.ensure_git_private_root(main) is None
        or not _write_atomic(record, json.dumps(payload, sort_keys=True) + "\n")
    ):
        typer.echo("· release push: the record could not be written; the push gate stays local")
        return RELEASE_PUSH_NOT_TAKEN
    typer.echo(
        f"✓ release push armed for B {sha[:12]} with {tag}: every release key has a proof; the "
        "pre-push hook re-reads them at the push"
    )
    return 0


def release_push_hook(
    sha: str,
    tag: str,
    hive: str = "",
    gate: str = "",
    *,
    monotonic: Callable[[], float] | None = None,
) -> int:
    """The pre-push hook's step 2 check (RX.6), through ``scripts/release_push_gate.py hook``,
    called by ``scripts/main-push-gate.sh`` only for a push carrying a tag ref beside the
    integration branch while a release-push record exists.

    0 -- the hook skips its local gate -- only when step 2 is on, the record names exactly this
    B and tag on this host, the tag still names the integration branch's tip B, and B's release
    profile reads green now with the ``release-exact`` source (every attestation re-verified at
    use; a local red wins).  Read only: no key runs, nothing is dispatched or waited on (the
    push's connection is already open, RX.4) and nothing is written.  Every other outcome is
    :data:`RELEASE_PUSH_NOT_TAKEN`, and the hook runs today's local gate.

    The re-read is the hook's whole cost (bh-34saje) and it is kept on purpose: it is the
    guard that every release key of B is still proven at the push (a local red recorded since
    ``prepare``, an attestation past its TTL, the switch turned off), and it runs no key, so it
    repeats no proven work.  ``monotonic`` (injected; default the real clock at call time) only
    times it for the release log."""
    from . import host

    now = monotonic or time.monotonic
    started = now()
    entry, _cmd, refusal = _resolve(hive, gate)
    if refusal:
        return RELEASE_PUSH_NOT_TAKEN
    cfg = config.load()
    if not _release_push_on(cfg, entry):
        return RELEASE_PUSH_NOT_TAKEN
    main = registry.hive_dir(entry)
    record = _read_json(_release_push_record(main))
    if record.get("sha") != sha or record.get("tag") != tag or record.get("host") != host.host_id():
        typer.echo(
            f"· release push: no release-push record for {sha[:12]} with {tag} on this host — "
            "the push gate runs locally",
            err=True,
        )
        return RELEASE_PUSH_NOT_TAKEN
    target, why = _release_push_target(cfg, entry, main, tag)
    if target != sha:
        typer.echo(why or "· release push: the pushed commit is not B", err=True)
        return RELEASE_PUSH_NOT_TAKEN
    ok, lines, _missing = _release_push_read(entry, cfg, sha)
    typer.echo("\n".join(lines), err=True)
    if not ok:
        typer.echo(
            f"• release push: B {sha[:12]} does not read green now — the push gate runs locally",
            err=True,
        )
        return RELEASE_PUSH_NOT_TAKEN
    typer.echo(
        f"✓ release push: every release key of B {sha[:12]} has a proof (release-exact read, "
        f"RX.6) — skipping the local push gate (read in {now() - started:.1f}s)",
        err=True,
    )
    return 0


@app.command("await")
def await_cmd(
    rev: str = _REV,
    gate: str = _GATE,
    hive: str = _HIVE,
    timeout: int = typer.Option(1800, "--timeout", help="seconds to wait before giving up"),
    poll: float = typer.Option(5.0, "--poll", help="seconds between ledger reads"),
    if_pending: bool = typer.Option(
        False,
        "--if-pending",
        help="exit 0 immediately when NO background gate is pending for this tree (for "
        "`just release`'s pre-flight, which must not block an ordinary release with no "
        "bump gate in flight; `just push` itself no longer calls `await` at all — see "
        "`_refuse-if-bump-pending` in the justfile)",
    ),
):
    """BLOCK until REV's tree has a verdict. Exit 0 iff GREEN.

    **ONE PREDICATE, SHARED WITH `preview` (bh-d3u1o).** The ledger — `validation_ledger.verdict`,
    the exact lookup `preview`'s "green" line and the pre-push hook both use — is read FIRST and is
    ALWAYS authoritative: a recorded verdict answers the question regardless of how it was earned,
    because a tree a foreground `just attest` proved green is exactly as green as one a background
    gate proved. The background-gate marker is bookkeeping for HOW TO WAIT, never a second gate on
    top of an existing verdict — before this it was read first, so a tree with a real green verdict
    but no marker (the fix-forward shape below) was refused here while `preview` had already
    called it GO, two answers to one question under one name.

    THE FIX-FORWARD SHAPE THIS FIXES: `just bump`'s background gate fires on the bump tree, goes
    RED, gets fixed forward in a couple of commits (a NEW tree), which is then proven by hand with
    `just attest` — genuinely green, with no marker naming it (the marker still names the old,
    abandoned tree). That tree used to fail here and pass in `preview`; now both agree.

    This is still where "the push waits on a verdict" is implemented, and the reason the push hook
    is no longer where green gets established. Not free, though: a hive declaring `work.always_run`
    (bh-ehmd8) pays that set on every hit, not milliseconds — see docs/WORK.md's "The always-run
    set" for the current cost, kept there rather than restated here so there is one place to keep
    it current.

    Three answers, kept apart on purpose:

    * **green** — exit 0, push. From the ledger alone; no marker required.
    * **red** — exit 1 immediately, do not wait out the timeout. Nothing has left the machine
      yet, so this is the good failure: bh-67utw's undo is still fully available.
    * **still running** — keep polling, once a genuine miss (no verdict at all) falls through to
      the marker. If the background process is gone with no verdict recorded, that is exit 1 too
      and names the log; a gate that died is not a gate that passed.

    `--if-pending` is the only leniency and it is narrower still now: it only ever applies on a
    genuine miss (no ledger verdict at all), where it skips if no marker exists for this tree
    either, i.e. no release is in flight. It cannot turn a pending, red, or crashed gate into a
    pass, and it removes no protection from an ordinary push — that push still meets the full
    pre-push gate, which runs on a miss exactly as it always did."""
    entry, cmd, refusal = _resolve(hive, gate)
    if refusal:
        typer.echo(f"{refusal} — cannot wait on a verdict", err=True)
        raise typer.Exit(REFUSED)

    deadline = time.monotonic() + timeout
    while True:
        # `cfg` is NOT threaded here (bh-ku9n9.19, item 2 — a deliberate partial): `_resolve`
        # already loads it, but only inside its own `try`, and does not return it — threading it
        # out would change a 2-caller shared helper's return shape for a `--poll`-throttled loop
        # (default 5s between reads) that pays one extra `config.load()` per poll. Worth doing
        # where a caller already holds `cfg` for free (`clean_checkout`, `check_push_main`,
        # `check`); not worth the ripple here for a config re-read this infrequent.
        #
        # THE MARKER IS FETCHED, BUT ONLY *ENFORCED* ON A GENUINE MISS, BELOW (bh-d3u1o) — the
        # ledger read right after it is what decides green/red, unconditionally on the marker.
        marker, tree = _marker_for_tree(entry, rev)
        cfg = config.load()
        if config.gate_model(cfg, entry) == "keys":
            from . import selective_validation

            # Step 2 (trust ADR Amendment RX, RX.6) only: B, the integration branch's tip, may
            # stand on its release-exact attestations.  Off, this is today's local read exactly.
            exact = _release_push_commit(cfg, entry, rev)
            if selective_validation.attested_green(
                entry, cfg, rev, "release", release_commit=exact
            ):
                suffix = " (release-exact read, RX.6)" if exact else ""
                typer.echo(f"✓ attested green: release profile at tree {tree[:12]}{suffix}")
                return
        hit = validation_ledger.verdict(entry, rev, cmd)
        if hit is not None and validation_ledger.is_qualifying_green(hit):
            when = datetime.datetime.fromtimestamp(float(hit["at"])).astimezone()
            typer.echo(
                f"✓ attested green: tree {tree[:12]} passed {cmd!r} at "
                f"{when.isoformat(timespec='seconds')} — safe to push"
            )
            return
        if hit is not None:
            outcome = str(hit.get("verdict", "non-green")).upper()
            typer.echo(
                f"✗ the bump tree is {outcome} (exit {hit.get('rc')!r} from {cmd!r}) "
                "— DO NOT PUSH.\n"
                f"  Nothing has left this machine, so the bump is still fully reversible:\n"
                f"      {config.BINARY_ALIAS} release recover\n"
                f"  gate output: {_marker_log(entry, marker or {}, tree)}",
                err=True,
            )
            raise typer.Exit(REFUSED)
        if marker is None:
            if if_pending:
                typer.echo(f"• no bump gate pending for {rev} ({tree[:12]}) — nothing to wait on")
                return
            typer.echo(
                f"✗ no background gate was fired for {rev} ({tree[:12]}) and nothing has "
                f"attested it yet.\n"
                f"  A verdict nobody asked for cannot arrive. Fire one:\n"
                f"      {config.BINARY_ALIAS} release attest {rev} --background",
                err=True,
            )
            raise typer.Exit(REFUSED)
        alive = _still_running(marker)
        if alive is False:
            typer.echo(
                f"✗ the background gate (pid {marker.get('pid')}) exited WITHOUT recording a "
                f"verdict for {tree[:12]} — it crashed, was killed, or never started.\n"
                f"  That is not a pass. Read {_marker_log(entry, marker, tree)} and re-run:\n"
                f"      {config.BINARY_ALIAS} release attest {rev}",
                err=True,
            )
            raise typer.Exit(REFUSED)
        if time.monotonic() >= deadline:
            typer.echo(
                f"✗ timed out after {timeout}s waiting for a {cmd!r} verdict on {tree[:12]}.\n"
                f"  A timeout is NOT a pass — the gate may still be running "
                f"({_marker_log(entry, marker, tree)}). Wait longer with --timeout, or re-run it.",
                err=True,
            )
            raise typer.Exit(REFUSED)
        time.sleep(poll)


def _release_push_commit(cfg, entry, rev: str) -> str | None:
    """B for ``await`` under step 2 (RX.6) when REV resolves to the integration branch's tip B,
    else ``None``: today's local read, with nothing read past the config when step 2 is off."""
    if not _release_push_on(cfg, entry):
        return None
    main = registry.hive_dir(entry)
    commit = _commit_of(main, rev)
    _branch, tip = _integration_tip(cfg, entry, main)
    return commit if commit and commit == tip else None


@app.command("pending")
def pending(rev: str = _REV, gate: str = _GATE, hive: str = _HIVE):
    """Exit 0 iff a bump-gate marker is live for REV's tree, 1 otherwise — no output either way.

    `just push`'s pre-flight (bh-8c2yo) consults this to refuse landing main while `just bump`'s
    background gate marker still names HEAD, rather than waiting the gate out (`await`'s job)
    and then pushing main without ever pushing the tag. Prints nothing on purpose: the caller
    owns the wording of its own refusal.

    Reads the marker through `_marker_for_tree` — the SAME test `await` waits on, not a second
    parser. **FAILS OPEN**: no hive, an unresolvable gate, an absent or unreadable marker, or a
    marker for a different tree are ALL "not pending" (exit 1) — identically to how `await`
    treats every one of those as nothing to wait on. A pending gate's verdict (green, red, or
    still running) does not matter here; only whether one is in flight for THIS tree does."""
    entry, _cmd, refusal = _resolve(hive, gate)
    if refusal:
        raise typer.Exit(REFUSED)
    marker, _tree = _marker_for_tree(entry, rev)
    raise typer.Exit(0 if marker is not None else REFUSED)


def _ls_remote(main: Path, remote: str, pattern: str) -> tuple[int, list[str]]:
    """`(rc, lines)` from a real `git ls-remote` against the REMOTE — never a local
    remote-tracking ref, which a failed push may never have updated and which is precisely how
    the 0.11.5 incident got reported as a success (`scripts/push-main.sh`, bh-53o8f).

    Unpiped, and the rc is returned rather than inferred from empty output: "" is a legitimate
    answer meaning *the ref is not there*, and folding "I could not look" into it is bh-dt2d9."""
    res = subprocess.run(
        ["git", "-C", str(main), "ls-remote", remote, pattern],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode, [ln for ln in (res.stdout or "").splitlines() if ln.strip()]


def _remote_refs_containing(main: Path, remote: str, bump_sha: str) -> tuple[int, list[str], str]:
    """Measure whether *any* advertised ref on REMOTE contains ``bump_sha``.

    ``ls-remote`` is the authority for which refs exist; local remote-tracking refs are never
    evidence.  Each advertised commit must also be an object this clone holds so ancestry can be
    proved with ``merge-base --is-ancestor``.  An unknown object is not read as "does not
    contain": it makes the whole answer unmeasurable.  Peeled annotated-tag rows are preferred
    over their tag-object rows so an ordinary annotated tag remains measurable.
    """
    rc, lines = _ls_remote(main, remote, "refs/*")
    if rc != 0:
        return UNMEASURABLE, [], f"git ls-remote exited {rc}"

    advertised: dict[str, str] = {}
    peeled: set[str] = set()
    for line in lines:
        fields = line.split()
        if len(fields) < 2:
            return UNMEASURABLE, [], f"malformed ls-remote row: {line!r}"
        sha, ref = fields[0], fields[1]
        if ref.endswith("^{}"):
            base = ref[:-3]
            advertised[base] = sha
            peeled.add(base)
        elif ref not in peeled:
            advertised[ref] = sha

    containing: list[str] = []
    for ref, sha in sorted(advertised.items()):
        exists = subprocess.run(
            ["git", "-C", str(main), "rev-parse", "--verify", "-q", f"{sha}^{{commit}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if exists.returncode != 0:
            kind = subprocess.run(
                ["git", "-C", str(main), "cat-file", "-t", sha],
                capture_output=True,
                text=True,
                check=False,
            )
            if kind.returncode == 0 and kind.stdout.strip() in ("blob", "tree", "tag"):
                # Held but not a commit (or an annotated tag peeling to one): it cannot carry
                # the bump, so it is measured as "does not contain".
                continue
            return (
                UNMEASURABLE,
                [],
                f"{ref} points at {sha[:12]}, an object this clone does not hold",
            )
        anc = subprocess.run(
            ["git", "-C", str(main), "merge-base", "--is-ancestor", bump_sha, sha],
            capture_output=True,
            text=True,
            check=False,
        )
        if anc.returncode not in (0, 1):
            return UNMEASURABLE, [], f"could not compare {bump_sha[:12]} with {ref} ({sha[:12]})"
        if anc.returncode == 0:
            containing.append(ref)
    return 0, containing, ""


def recovery_decision(main: Path, tag: str, bump_sha: str, remote: str = "origin", branch="main"):
    """`(exit_code, detail)` for "a bump failed to push — which of bh-67utw's two cases is this?"

    **THE BRANCH TURNS ON MEASURED REMOTE STATE.** The tag and every advertised remote ref are
    read with `ls-remote` against the actual remote, never assumed and never inferred from local
    remote-tracking refs. The tag is the point of no return because its arrival may fire
    `.github/workflows/release.yml`; containment by any other remote ref also closes the automatic
    rewrite path because the bump is no longer demonstrably local-only.

    Four answers, and the fourth is why this returns a code rather than a bool:

    * **3, cannot measure.** `ls-remote` failed, or the remote's main sha is not an object we
      hold. NEITHER case is chosen. A recovery that rewrites history on a guess is the one
      outcome worse than doing nothing.
    * **1, tag IS on the remote — bh-67utw case B.** Leave it alone. A published tag is never
      deleted or moved; a failed release rolls FORWARD with a new version.
    * **2, tag is NOT on the remote but the bump sha IS on remote main.** The half-done release
      bh-zfvbp names: main published, nothing released, undo already closed. The only correct
      move is to finish it by pushing the tag. An atomic push (`--atomic`, both refs or neither)
      is what stops this being reachable in the first place; it is measured for anyway, because
      a state that "cannot happen" is exactly the one nobody checks for.
    * **0, tag absent AND the bump sha is nowhere on the remote — bh-67utw case A.** Nothing
      left; the undo is safe. The default command only reports this decision; the separately
      explicit apply path owns the one guarded rewrite implementation."""
    rc, lines = _ls_remote(main, remote, f"refs/tags/{tag}")
    if rc != 0:
        return UNMEASURABLE, (
            f"✗ COULD NOT MEASURE whether {tag} reached {remote} (`git ls-remote` exited {rc}).\n"
            f"  This is NOT 'the tag never left'. The whole recovery branch turns on this one\n"
            f"  fact and it must never be assumed — check by hand before doing anything:\n"
            f"      git ls-remote --tags {remote} {tag}"
        )
    if lines:
        return REFUSED, (
            f"✗ {tag} IS ON {remote} — measured, {lines[0].split()[0][:12]}.\n"
            f"  bh-67utw case B: the tag is published. .github/workflows/release.yml fires on\n"
            f"  `push: tags: v*`, so a release workflow may already have run and anything\n"
            f"  downstream may already have consumed this version. DO NOT delete or move it.\n"
            f"  A failed release rolls FORWARD: fix, and bump again to the next version."
        )

    head_rc, head_lines = _ls_remote(main, remote, f"refs/heads/{branch}")
    if head_rc != 0:
        return UNMEASURABLE, (
            f"✗ {tag} is not on {remote}, but COULD NOT MEASURE {branch} there "
            f"(`git ls-remote` exited {head_rc}).\n"
            f"  Half the fact is not the fact: if the bump commit already landed on {branch} the\n"
            f"  undo is closed regardless of the tag. Check by hand:\n"
            f"      git ls-remote --heads {remote} {branch}"
        )
    remote_head = head_lines[0].split()[0] if head_lines else ""
    landed = False
    if remote_head:
        anc = subprocess.run(
            ["git", "-C", str(main), "merge-base", "--is-ancestor", bump_sha, remote_head],
            capture_output=True,
            text=True,
            check=False,
        )
        if anc.returncode not in (0, 1):
            return UNMEASURABLE, (
                f"✗ {tag} is not on {remote}, but COULD NOT MEASURE whether {bump_sha[:12]} is\n"
                f"  already on {remote}/{branch} ({remote_head[:12]} is not an object this clone\n"
                f"  holds — `git fetch {remote}` first). Undo nothing until you know."
            )
        landed = anc.returncode == 0

    if landed:
        return HALF_DONE, (
            f"✗ HALF-DONE RELEASE: {remote}/{branch} already carries the bump {bump_sha[:12]},\n"
            f"  but {tag} is NOT on {remote} — measured both with ls-remote.\n"
            f"  bh-zfvbp's worst state: main is published so bh-67utw's undo is already closed,\n"
            f"  yet nothing is released — the workflow fires on the TAG, so there is no wheel,\n"
            f"  no tap, no latest. The only correct move is to FINISH it:\n"
            f"      git push {remote} {tag}\n"
            f"  This state should be unreachable — the release pushes main and its tag in one\n"
            f"  `git push --atomic` (both or neither). If you are reading this, something pushed\n"
            f"  {branch} on its own."
        )
    all_rc, containing, why = _remote_refs_containing(main, remote, bump_sha)
    if all_rc != 0:
        return UNMEASURABLE, (
            f"✗ {tag} is not on {remote} and {remote}/{branch} does not carry the bump, but\n"
            f"  COULD NOT MEASURE every other advertised ref ({why}). This is NOT proof that\n"
            f"  {bump_sha[:12]} never left. Fetch or otherwise make the remote objects\n"
            f"  measurable, then retry; undo nothing until every ref is accounted for."
        )
    if containing:
        refs = ", ".join(containing)
        return REFUSED, (
            f"✗ {tag} is not on {remote}, but {bump_sha[:12]} IS CONTAINED by remote ref(s):\n"
            f"      {refs}\n"
            f"  The bump left this machine. Do not rewrite it or delete its local tag; inspect\n"
            f"  the remote publication and roll forward or remove only the unpublished branch\n"
            f"  through an independently reviewed operation."
        )
    return 0, (
        f"✓ SAFE TO UNDO: {tag} is not on {remote} and {bump_sha[:12]} is on no {remote} ref —\n"
        f"  measured with ls-remote against the actual remote, not a local tracking ref.\n"
        f"  bh-67utw case A: nothing left this machine, so the bump can be rewritten away\n"
        f"  completely. By default this verb does not do it — inspect the guarded plan with\n"
        f"  `bh release recover {bump_sha[:12]} --dry-run`, or execute it explicitly with\n"
        f"  `bh release recover {bump_sha[:12]} --apply`. The operation creates a backup ref,\n"
        f"  then runs\n"
        f"  `git rebase --rebase-merges --onto <pre-bump> <bump> {branch}` for a buried bump or\n"
        f"  the equivalent tip rewrite, then diffs against the backup to prove only the\n"
        f"  allowlisted release files moved before deleting the local tag (bh-67utw)."
    )


_RECOVERY_PATHS = _RELEASE_METADATA_PATHS


def _git(main: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(main), *args], capture_output=True, text=True, check=False
    )


def _local_recovery_plan(
    main: Path, branch: str, tag: str, bump_sha: str
) -> tuple[dict[str, object] | None, str]:
    """Return the exact local rewrite plan, or a refusal that authorises no mutation."""
    status = _git(main, "status", "--porcelain=v1", "--untracked-files=normal")
    if status.returncode != 0:
        return None, f"could not read worktree status (git exited {status.returncode})"
    if status.stdout:
        return None, "the managed main worktree is dirty"

    current = _git(main, "symbolic-ref", "--quiet", "--short", "HEAD")
    if current.returncode != 0 or current.stdout.strip() != branch:
        got = current.stdout.strip() or "detached HEAD"
        return None, f"the managed worktree is on {got!r}, not {branch!r}"

    head = _git(main, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")
    if head.returncode != 0 or not head.stdout.strip():
        return None, f"cannot resolve local branch {branch!r}"
    old_head = head.stdout.strip()

    tags = _git(main, "tag", "--points-at", bump_sha)
    local_tags = sorted(t for t in tags.stdout.splitlines() if t.strip())
    if tags.returncode != 0 or local_tags != [tag]:
        shown = ", ".join(local_tags) if local_tags else "none"
        return None, f"the bump must have exactly one local tag, {tag!r}; found {shown}"
    tag_ref = _git(main, "rev-parse", "--verify", f"refs/tags/{tag}")
    tag_commit = _git(main, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if (
        tag_ref.returncode != 0
        or tag_commit.returncode != 0
        or tag_commit.stdout.strip() != bump_sha
    ):
        return None, f"local tag {tag!r} does not resolve exactly to bump {bump_sha[:12]}"

    ancestry = _git(main, "merge-base", "--is-ancestor", bump_sha, old_head)
    if ancestry.returncode != 0:
        return None, f"bump {bump_sha[:12]} is not an ancestor of local {branch}"
    first_parent = _git(main, "rev-list", "--first-parent", old_head)
    if first_parent.returncode != 0 or bump_sha not in first_parent.stdout.splitlines():
        return None, f"bump {bump_sha[:12]} is not on {branch}'s first-parent line"

    parents = _git(main, "rev-list", "--parents", "-n", "1", bump_sha)
    fields = parents.stdout.split()
    if parents.returncode != 0 or len(fields) != 2:
        return None, "the bump is a root or merge commit; there is no exact single pre-bump parent"
    pre_bump = fields[1]

    changed = _git(main, "diff-tree", "--no-commit-id", "--name-only", "-r", pre_bump, bump_sha)
    paths = frozenset(p for p in changed.stdout.splitlines() if p.strip())
    if changed.returncode != 0 or not paths:
        return None, "the bump has no measurable file diff"
    unexpected = sorted(paths - _RECOVERY_PATHS)
    if unexpected:
        return None, (
            "the bump changes non-release file(s): "
            + ", ".join(unexpected)
            + "; allowlist is "
            + ", ".join(sorted(_RECOVERY_PATHS))
        )

    return {
        "old_head": old_head,
        "pre_bump": pre_bump,
        "tag_ref": tag_ref.stdout.strip(),
        "paths": paths,
    }, ""


def _recovery_backup_ref(bump_sha: str) -> str:
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"refs/bh/release-recovery/{stamp}-{bump_sha[:12]}-{uuid.uuid4().hex[:8]}"


def _ref_sha(main: Path, ref: str) -> str:
    res = _git(main, "rev-parse", "--verify", "-q", ref)
    return res.stdout.strip() if res.returncode == 0 else ""


def _rebase_in_progress(main: Path) -> bool:
    for name in ("rebase-merge", "rebase-apply"):
        resolved = _git(main, "rev-parse", "--git-path", name)
        if resolved.returncode != 0:
            return True  # cannot prove absence, so every boundary must refuse
        path = Path(resolved.stdout.strip())
        if not path.is_absolute():
            path = main / path
        if path.exists():
            return True
    return False


def _untracked_paths_blocking(main: Path, target: str) -> list[str]:
    """Untracked/ignored paths a reset to TARGET could overwrite; never remove them."""
    tracked = _git(main, "ls-tree", "-r", "--name-only", "-z", target)
    if tracked.returncode != 0:
        return ["<could not enumerate target paths>"]
    target_paths = [p for p in tracked.stdout.split("\0") if p]
    other_paths: set[str] = set()
    for args in (
        ("ls-files", "--others", "--exclude-standard", "--directory", "-z"),
        ("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"),
    ):
        others = _git(main, *args)
        if others.returncode != 0:
            return ["<could not enumerate untracked paths>"]
        other_paths.update(p.rstrip("/") for p in others.stdout.split("\0") if p)
    return sorted(
        other
        for other in other_paths
        if any(tracked == other or tracked.startswith(other + "/") for tracked in target_paths)
    )


def _rollback_proof(
    main: Path,
    branch: str,
    tag: str,
    bump_sha: str,
    remote: str,
    plan: dict[str, object],
    backup: str,
    staged_ref: str,
    staged_head: str,
) -> tuple[bool, str]:
    errors: list[str] = []
    old_head = str(plan["old_head"])
    tag_ref = str(plan["tag_ref"])
    if _ref_sha(main, f"refs/heads/{branch}") != old_head:
        errors.append(f"{branch} is not exactly the saved head {old_head[:12]}")
    if _ref_sha(main, f"refs/tags/{tag}") != tag_ref:
        errors.append(f"{tag} is not exactly the saved tag object {tag_ref[:12]}")
    if _ref_sha(main, backup) != old_head:
        errors.append(f"backup {backup} is not exactly the saved head")
    if _ref_sha(main, staged_ref) != staged_head:
        errors.append(f"recovery ref {staged_ref} is not exactly the staged rewrite")
    if _rebase_in_progress(main):
        errors.append("rebase state remains")
    status = _git(main, "status", "--porcelain=v1", "--untracked-files=normal")
    if status.returncode != 0 or status.stdout:
        errors.append("worktree/index are not clean")
    remote_code, _remote_detail = recovery_decision(
        main, tag, bump_sha, remote=remote, branch=branch
    )
    if remote_code != 0:
        errors.append(f"remote state is no longer case A (exit {remote_code})")
    return (not errors), "; ".join(errors)


def _rollback_recovery(
    main: Path,
    branch: str,
    tag: str,
    bump_sha: str,
    remote: str,
    plan: dict[str, object],
    backup: str,
    staged_ref: str,
    staged_head: str,
) -> tuple[bool, str]:
    """CAS-restore only the branch installed by us; never overwrite another actor's move."""
    errors: list[str] = []
    old_head = str(plan["old_head"])
    collisions = _untracked_paths_blocking(main, old_head)
    if _rebase_in_progress(main):
        errors.append("unexpected rebase state in main; not touched")

    current = _ref_sha(main, f"refs/heads/{branch}")
    if current != staged_head:
        errors.append(
            f"{branch} moved concurrently to {current[:12] or '<missing>'}; not overwritten"
        )
    if collisions:
        errors.append("untracked content blocks safe branch restore: " + ", ".join(collisions))
    tag_now = _ref_sha(main, f"refs/tags/{tag}")
    if tag_now and tag_now != str(plan["tag_ref"]):
        errors.append("the local tag moved concurrently and was not overwritten")

    if not errors:
        tag_command = (
            f"verify refs/tags/{tag} {plan['tag_ref']}"
            if tag_now
            else f"create refs/tags/{tag} {plan['tag_ref']}"
        )
        commands = "\n".join(
            (
                "start",
                f"verify {backup} {old_head}",
                f"verify {staged_ref} {staged_head}",
                tag_command,
                f"update refs/heads/{branch} {old_head} {staged_head}",
                "prepare",
                "commit",
                "",
            )
        )
        restored_refs = subprocess.run(
            ["git", "-C", str(main), "update-ref", "--stdin"],
            input=commands,
            capture_output=True,
            text=True,
            check=False,
        )
        if restored_refs.returncode != 0:
            errors.append("atomic rollback ref CAS failed; no concurrent ref was overwritten")
        elif _git(main, "reset", "--no-recurse-submodules", "--merge", "HEAD").returncode != 0:
            errors.append("could not synchronize the worktree without a destructive reset")

    proved, proof_detail = _rollback_proof(
        main, branch, tag, bump_sha, remote, plan, backup, staged_ref, staged_head
    )
    if proof_detail:
        errors.append(proof_detail)
    return proved and not errors, "; ".join(dict.fromkeys(errors))


def _rollback_suffix(ok: bool, detail: str, backup: str, staged_ref: str) -> str:
    refs = f"backup {backup} and staged recovery ref {staged_ref} retained"
    if ok:
        return f" Original state restored and proved; {refs}."
    return f" ROLLBACK FAILED/incomplete: {detail}. {refs}."


def _staged_recovery_ref(bump_sha: str) -> str:
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"refs/bh/release-recovery-staged/{stamp}-{bump_sha[:12]}-{uuid.uuid4().hex[:8]}"


def _stage_recovery(
    main: Path,
    bump_sha: str,
    backup: str,
    plan: dict[str, object],
) -> tuple[str, str, frozenset[str], str]:
    """Build the rewrite in a detached worktree rooted at the exact planned old head."""
    stage_ref = _staged_recovery_ref(bump_sha)
    with tempfile.TemporaryDirectory(prefix="bh-release-recovery-") as raw_stage:
        stage = Path(raw_stage)
        added = _git(main, "worktree", "add", "--detach", str(stage), str(plan["old_head"]))
        if added.returncode != 0:
            return "", stage_ref, frozenset(), "could not create detached staging worktree"
        staged_head = ""
        paths: frozenset[str] = frozenset()
        refusal = ""
        try:
            rebased = _git(
                stage,
                "rebase",
                "--rebase-merges",
                "--onto",
                str(plan["pre_bump"]),
                bump_sha,
                str(plan["old_head"]),
            )
            if rebased.returncode != 0:
                _git(stage, "rebase", "--abort")
                refusal = "merge-preserving staged rewrite failed"
            else:
                staged_head = _ref_sha(stage, "HEAD")
                excluded = _git(stage, "merge-base", "--is-ancestor", bump_sha, staged_head)
                status = _git(stage, "status", "--porcelain=v1", "--untracked-files=normal")
                after_diff = _git(stage, "diff", "--name-only", staged_head, backup)
                paths = frozenset(p for p in after_diff.stdout.splitlines() if p.strip())
                if (
                    not staged_head
                    or excluded.returncode != 1
                    or status.returncode != 0
                    or status.stdout
                    or _rebase_in_progress(stage)
                    or after_diff.returncode != 0
                    or bool(paths - _RECOVERY_PATHS)
                ):
                    refusal = "detached staged rewrite proof failed"
                elif _git(main, "update-ref", stage_ref, staged_head, "0" * 40).returncode != 0:
                    refusal = "could not retain the staged recovery ref"
        finally:
            removed = _git(main, "worktree", "remove", "--force", str(stage))
        if removed.returncode != 0:
            return "", stage_ref, paths, "could not remove detached staging worktree"
        if refusal:
            return "", stage_ref, paths, refusal
    return staged_head, stage_ref, paths, ""


def _install_recovery_transaction(
    main: Path,
    branch: str,
    tag: str,
    staged_head: str,
    backup: str,
    staged_ref: str,
    plan: dict[str, object],
) -> subprocess.CompletedProcess[str]:
    """CAS-install the staged rewrite only while every planned ref is still exact."""
    commands = "\n".join(
        (
            "start",
            f"verify {backup} {plan['old_head']}",
            f"verify {staged_ref} {staged_head}",
            f"delete refs/tags/{tag} {plan['tag_ref']}",
            f"update refs/heads/{branch} {staged_head} {plan['old_head']}",
            "prepare",
            "commit",
            "",
        )
    )
    return subprocess.run(
        ["git", "-C", str(main), "update-ref", "--stdin"],
        input=commands,
        capture_output=True,
        text=True,
        check=False,
    )


def _verify_final_refs_transaction(
    main: Path,
    branch: str,
    tag: str,
    new_head: str,
    backup: str,
    staged_ref: str,
    old_head: str,
) -> subprocess.CompletedProcess[str]:
    """Final no-op CAS fence: exact branch/backup values and exact tag absence, atomically."""
    commands = "\n".join(
        (
            "start",
            f"verify refs/heads/{branch} {new_head}",
            f"verify {backup} {old_head}",
            f"verify {staged_ref} {new_head}",
            f"verify refs/tags/{tag} {'0' * 40}",
            "prepare",
            "commit",
            "",
        )
    )
    return subprocess.run(
        ["git", "-C", str(main), "update-ref", "--stdin"],
        input=commands,
        capture_output=True,
        text=True,
        check=False,
    )


def _final_recovery_proof(
    main: Path,
    branch: str,
    tag: str,
    bump_sha: str,
    remote: str,
    plan: dict[str, object],
    backup: str,
    staged_ref: str,
    new_head: str,
) -> tuple[int, str]:
    """Re-prove every success invariant after the tag transaction."""
    errors: list[str] = []
    branch_now = _ref_sha(main, f"refs/heads/{branch}")
    if branch_now != new_head:
        errors.append(f"{branch} no longer equals rewritten head {new_head[:12]}")
    excluded = _git(main, "merge-base", "--is-ancestor", bump_sha, branch_now or new_head)
    if excluded.returncode != 1:
        errors.append("the rewritten branch does not prove bump exclusion")
    if _ref_sha(main, backup) != str(plan["old_head"]):
        errors.append("the backup no longer equals the saved old head")
    if _ref_sha(main, staged_ref) != new_head:
        errors.append("the staged recovery ref no longer equals the rewritten head")
    if _ref_sha(main, f"refs/tags/{tag}"):
        errors.append(f"local tag {tag} still exists")
    if _rebase_in_progress(main):
        errors.append("rebase state remains")
    status = _git(main, "status", "--porcelain=v1", "--untracked-files=normal")
    if status.returncode != 0 or status.stdout:
        errors.append("worktree/index are not clean")
    remote_code, _remote_detail = recovery_decision(
        main, tag, bump_sha, remote=remote, branch=branch
    )
    if remote_code != 0:
        errors.append(f"remote state is no longer case A (exit {remote_code})")
    fenced = _verify_final_refs_transaction(
        main, branch, tag, new_head, backup, staged_ref, str(plan["old_head"])
    )
    if fenced.returncode != 0:
        errors.append("final atomic branch/backup/tag CAS fence failed")
    return (0 if not errors else remote_code or REFUSED), "; ".join(errors)


def _apply_recovery(
    main: Path,
    branch: str,
    tag: str,
    bump_sha: str,
    remote: str,
    plan: dict[str, object],
) -> tuple[int, str]:
    """Stage away from main, then CAS-install case A; rollback only our installed ref."""
    backup = _recovery_backup_ref(bump_sha)
    made = _git(main, "update-ref", backup, str(plan["old_head"]), "0" * 40)
    if made.returncode != 0:
        return REFUSED, f"✗ could not create backup ref {backup}; nothing was rewritten"

    new_head, staged_ref, after_paths, stage_refusal = _stage_recovery(main, bump_sha, backup, plan)
    if stage_refusal:
        retained_stage = _ref_sha(main, staged_ref)
        return REFUSED, (
            f"✗ {stage_refusal}; main and {tag} were never changed. Backup retained at {backup}"
            + (f"; staged recovery ref retained at {staged_ref}" if retained_stage else "")
            + "."
        )

    # Re-measure after the potentially long detached rewrite, while main is still untouched.
    remote_code, remote_detail = recovery_decision(
        main, tag, bump_sha, remote=remote, branch=branch
    )
    if remote_code != 0:
        return remote_code, (
            f"{remote_detail}\n✗ remote state changed while staging; main and {tag} were never "
            f"changed. Backup {backup} and recovery ref {staged_ref} are retained."
        )

    preinstall_errors: list[str] = []
    if _ref_sha(main, f"refs/heads/{branch}") != str(plan["old_head"]):
        preinstall_errors.append(
            f"{branch} advanced from planned head {str(plan['old_head'])[:12]}"
        )
    if _ref_sha(main, f"refs/tags/{tag}") != str(plan["tag_ref"]):
        preinstall_errors.append(f"local tag {tag} changed")
    if _ref_sha(main, backup) != str(plan["old_head"]):
        preinstall_errors.append("backup changed")
    if _ref_sha(main, staged_ref) != new_head:
        preinstall_errors.append("staged recovery ref changed")
    if _rebase_in_progress(main):
        preinstall_errors.append("unexpected rebase state appeared in main")
    status = _git(main, "status", "--porcelain=v1", "--untracked-files=normal")
    if status.returncode != 0 or status.stdout:
        preinstall_errors.append("main worktree/index are no longer clean")
    # ``status`` is silent about an ignored file, and ``reset --merge`` below writes over one.
    if issue := worktree.merge_workspace_issue(main, new_head, str(plan["old_head"])):
        preinstall_errors.append(issue)
    if preinstall_errors:
        return REFUSED, (
            f"✗ recovery install refused: {'; '.join(preinstall_errors)}. No planned ref was "
            f"changed; concurrent main state was left intact. Backup {backup} and staged "
            f"recovery ref {staged_ref} are retained."
        )

    installed = _install_recovery_transaction(main, branch, tag, new_head, backup, staged_ref, plan)
    if installed.returncode != 0:
        why = (installed.stderr or installed.stdout or "git update-ref refused").strip()
        return REFUSED, (
            f"✗ recovery install CAS failed; main/tag were not changed and concurrent state was "
            f"not overwritten ({why}). Backup {backup} and staged recovery ref {staged_ref} "
            f"are retained."
        )

    # Synchronize to whichever HEAD is current at execution time. `reset --merge new_head` would
    # move a concurrently advanced branch back to our staged commit; `HEAD` never changes the ref
    # and therefore cannot overwrite a post-install branch move. The exact-new-head proof below
    # still refuses that race.
    synced = _git(main, "reset", "--no-recurse-submodules", "--merge", "HEAD")
    if synced.returncode != 0:
        restored, rollback = _rollback_recovery(
            main, branch, tag, bump_sha, remote, plan, backup, staged_ref, new_head
        )
        suffix = _rollback_suffix(restored, rollback, backup, staged_ref)
        return REFUSED, f"✗ installed refs but could not safely synchronize main.{suffix}"

    final_code, final_detail = _final_recovery_proof(
        main, branch, tag, bump_sha, remote, plan, backup, staged_ref, new_head
    )
    if final_code != 0:
        restored, rollback = _rollback_recovery(
            main, branch, tag, bump_sha, remote, plan, backup, staged_ref, new_head
        )
        suffix = _rollback_suffix(restored, rollback, backup, staged_ref)
        return final_code, f"✗ final clean-slate proof failed: {final_detail}.{suffix}"

    paths = ", ".join(sorted(after_paths)) or "(no surviving tree difference)"
    return 0, (
        f"✓ RECOVERED {tag}: deleted the local tag and removed bump {bump_sha[:12]} from "
        f"{branch}.\n"
        f"  backup: {backup} -> {str(plan['old_head'])[:12]}\n"
        f"  staged: {staged_ref} -> {new_head[:12]}\n"
        f"  proof: detached rewrite from planned head; CAS-installed branch={new_head[:12]};\n"
        f"  bump absent, backup/staged refs exact, tag absent, no rebase state, clean worktree,\n"
        f"  every remote ref measured three times, and only allowlisted differences: {paths}"
    )


@app.command("recover")
def recover(
    rev: str = typer.Argument("HEAD", metavar="REV", help="the bump commit"),
    tag: str = typer.Option("", "--tag", help="the bump's tag (default: the tag at REV)"),
    remote: str = typer.Option("origin", "--remote"),
    branch: str = typer.Option("main", "--branch"),
    hive: str = _HIVE,
    apply: bool = typer.Option(
        False,
        "--apply",
        help="execute the guarded local case-A undo; all other measured states refuse unchanged",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="validate the complete local/remote undo plan and print it without changing refs",
    ),
):
    """A bump failed to push — MEASURE the remote and say which of bh-67utw's two cases this is.

    Read-only by default: it looks, decides, and names the next command. ``--dry-run`` additionally
    validates the exact local undo plan without changing refs. Only the explicit ``--apply`` path
    may mutate, and only after both the local plan and every advertised remote ref prove case A.

    Exit 0 = the tag never left, the undo is safe (case A). 1 = the tag is published, roll
    forward instead (case B). 2 = main landed without its tag, finish the release. 3 = the
    remote could not be read, so NOTHING is concluded."""
    if apply and dry_run:
        typer.echo("✗ choose --apply or --dry-run, not both; nothing was changed", err=True)
        raise typer.Exit(REFUSED)
    try:
        cfg = config.load()
        main = registry.hive_dir_for(cfg, hive)
    except Exception as exc:  # noqa: BLE001 — cannot locate the clone ⇒ cannot MEASURE anything
        typer.echo(
            f"✗ COULD NOT MEASURE: no clone to read the remote from "
            f"({type(exc).__name__}: {exc}). Nothing is concluded about {rev}.",
            err=True,
        )
        raise typer.Exit(UNMEASURABLE) from exc
    # `--verify …^{commit}` for the same reason as `attest`: a bare rev-parse hands back any
    # 40-hex string, and a recovery that "resolved" a typo would measure the remote for a commit
    # that does not exist and conclude, correctly and uselessly, that it never left.
    res = subprocess.run(
        ["git", "-C", str(main), "rev-parse", "--verify", "-q", f"{rev}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    bump_sha = (res.stdout or "").strip()
    if res.returncode != 0 or not bump_sha:
        typer.echo(f"✗ cannot resolve {rev!r} in {main}", err=True)
        raise typer.Exit(UNMEASURABLE)

    # A live background attestation is ownership/lifecycle state, not a
    # verdict.  Do not race it by removing the bump it is validating.  This
    # read intentionally uses the canonical-first legacy fallback and creates
    # nothing; `recover` is otherwise read-only unless --apply is explicit.
    entry = registry.entry_for_dir(cfg, main)
    marker, _tree = _marker_for_tree(entry, bump_sha) if entry else (None, "")
    if marker is not None:
        typer.echo(
            f"✗ RECOVERY REFUSED: background gate for {bump_sha[:12]} is still pending "
            f"(pid {marker.get('pid')!r}). Nothing was changed.\n"
            f"  Wait with `{config.BINARY_ALIAS} release await {bump_sha[:12]}` or inspect "
            f"{_marker_log(entry, marker, validation_ledger.tree_of(entry, bump_sha))}.",
            err=True,
        )
        raise typer.Exit(REFUSED)
    if not tag:
        at = subprocess.run(
            ["git", "-C", str(main), "tag", "--points-at", bump_sha],
            capture_output=True,
            text=True,
            check=False,
        )
        tags = [t.strip() for t in (at.stdout or "").splitlines() if t.strip()]
        if len(tags) != 1:
            typer.echo(
                f"✗ {'no' if not tags else 'more than one'} tag at {bump_sha[:12]}"
                f"{' (' + ', '.join(tags) + ')' if tags else ''} — name the bump's tag with"
                f" --tag. Guessing which tag a recovery is about is not acceptable here.",
                err=True,
            )
            raise typer.Exit(UNMEASURABLE)
        tag = tags[0]

    if apply or dry_run:
        plan, refusal = _local_recovery_plan(main, branch, tag, bump_sha)
        if plan is None:
            typer.echo(f"✗ RECOVERY REFUSED: {refusal}. Nothing was changed.", err=True)
            raise typer.Exit(REFUSED)

    code, detail = recovery_decision(main, tag, bump_sha, remote=remote, branch=branch)
    if code != 0 or not (apply or dry_run):
        typer.echo(detail, err=code != 0)
        raise typer.Exit(code)

    assert plan is not None  # established above; keeps the mutation path structurally explicit
    if dry_run:
        backup_shape = f"refs/bh/release-recovery/<timestamp>-{bump_sha[:12]}-<nonce>"
        paths = ", ".join(sorted(str(p) for p in plan["paths"]))
        typer.echo(
            f"{detail}\n"
            f"✓ DRY RUN ONLY — the guarded undo plan is valid; no ref or file was changed.\n"
            f"  create backup {backup_shape} at {str(plan['old_head'])[:12]}\n"
            f"  rewrite {branch} with `git rebase --rebase-merges --onto "
            f"{str(plan['pre_bump'])[:12]} {bump_sha[:12]} {branch}`\n"
            f"  re-measure every remote ref, prove only [{paths}] disappeared, then delete "
            f"local tag {tag}"
        )
        return

    apply_code, apply_detail = _apply_recovery(main, branch, tag, bump_sha, remote, plan)
    typer.echo(apply_detail, err=apply_code != 0)
    if apply_code == 0:
        lane_end(bump_sha, why="the release was abandoned (bh release recover --apply)")
    raise typer.Exit(apply_code)


def _project_pin(main: Path) -> tuple[str, str]:
    """`(name, version)` from the clone's `[project]` table, or `("", "")` when unreadable.

    The same single source of truth `scripts/release-pin.sh` reads, and for its reason: a second
    place to spell a version is a second place for it to be wrong. Unreadable is not an error
    here — it degrades the two checks that need it to "could not check", which is this verb's
    whole failure direction."""
    import tomllib

    try:
        project = tomllib.loads((main / "pyproject.toml").read_text()).get("project", {})
        return str(project.get("name") or ""), str(project.get("version") or "")
    except Exception:  # noqa: BLE001 — no project metadata ⇒ "could not check", never a refusal
        return "", ""


def _cargo_pin(main: Path) -> str | None:
    """`[workspace.package] version` from the clone's Cargo.toml; `None` when the tree has no
    Cargo workspace (a pure-Python hive), `""` when there is one but it declares no version."""
    path = main / "Cargo.toml"
    if not path.is_file():
        return None
    try:
        package = tomllib.loads(path.read_text()).get("workspace", {}).get("package", {})
        return str(package.get("version") or "")
    except Exception:  # noqa: BLE001 — unreadable ⇒ "declares no version", reported as such
        return ""


def _versions_line(pin: str, crate: str | None) -> tuple[str, bool]:
    """The preview's `versions` report and whether the two disagree (the only refusal)."""
    if crate is None:
        return "  versions • pyproject only — no Cargo workspace in this tree", False
    if not (pin and crate):
        return (
            f"  versions • COULD NOT COMPARE — pyproject {pin or 'unreadable'}, "
            f"Cargo workspace {crate or 'no [workspace.package] version'}",
            False,
        )
    if pin != crate:
        return (
            f"  versions ✗ MISMATCH — pyproject {pin} but Cargo workspace {crate}\n"
            f"           the wheel and the crate must ship one version (ADR Decision 6); "
            f"run `python3 scripts/sync-shim-version.py` and re-check",
            True,
        )
    return f"  versions ✓ pyproject and Cargo workspace agree ({pin})", False


def _artifacts_lines(version: str) -> list[str]:
    from .release_artifacts import expected_artifacts

    lines = [f"  artifacts • a release of {version} publishes these files (ADR A12):"]
    lines += [
        f"           {a.kind:<14} {a.target or 'any':<26} {a.pattern}"
        for a in expected_artifacts(version)
    ]
    return lines


def _next_version(main: Path) -> str:
    """The version `cz bump` WOULD create, or `""` when it cannot be determined (bh-k5te9).

    ONE LOOKUP, SHARED, NOT A SECOND SPELLING OF IT. `scripts/next-version.sh` is what `just
    bump-preview` runs, so `preview --next` runs the same file rather than its own `cz` line —
    `--next` is a SUPERSET of `bump-preview` (that number, plus the tag and PyPI checks), and two
    paths to the same number is how a superset drifts into a contradiction.

    THE INCREMENT IS NEVER COMPUTED HERE. commitizen owns it and this repo sets
    `major_version_zero`, so a `feat` bumps MINOR — the exact case a hand-rolled semver guess
    gets wrong. Only cz's `bump: version X → Y` line is read.

    EVERY FAILURE IS "COULD NOT DETERMINE": no script (a hive that is not this repo), no `uv`, no
    commits to bump, a broken venv, a timeout. Same discipline as the tag and artifact checks —
    never a guess, and never a refusal."""
    import re

    script = main / "scripts" / "next-version.sh"
    if not script.exists():
        return ""
    try:
        out = subprocess.run(  # noqa: S603 — path from the hive clone, no shell, fixed argv
            [str(script)], cwd=main, capture_output=True, text=True, timeout=180
        ).stdout
    except Exception:  # noqa: BLE001 — cz unavailable/slow ⇒ "could not determine", not an error
        return ""
    # cz prints "bump: version 0.11.5 → 0.12.0"; `->` accepted too, so a non-UTF-8 console or a
    # future cz rendering does not silently become "could not determine".
    hit = re.search(r"bump: version \S+ (?:→|->) (\S+)", out)
    return hit.group(1) if hit else ""


def _published_artifact(project: str, version: str, timeout: float = 5.0):
    """Is `project`'s `version` ALREADY published on PyPI? `True` / `False` / **`None` = could
    not check** — plus the sentence to print, either way.

    The only check in `preview` that needs the network, so it is the only one that can be wrong
    because a wifi blinked. **`None` swallows everything that is not a definitive 404**: a
    timeout, DNS, a proxy, a 5xx, an SSL error. A preview that turned a network blip into "the
    path is blocked" would be a gate wearing a report's name, and an operator learns to ignore
    exactly that. 404 is the one negative answer PyPI actually asserts, so it is the only one
    read as "not published".

    Imported lazily like `prepush` above: `cli.py` imports this module at startup and `urllib`
    is not worth taxing every `bh` invocation for one read-only verb."""
    import urllib.error
    import urllib.request

    url = f"https://pypi.org/pypi/{project}/{version}/json"
    try:
        with urllib.request.urlopen(url, timeout=timeout):  # noqa: S310 — literal https URL
            return True, (
                f"✗ {project} {version} IS ALREADY ON PyPI — {url}\n"
                f"           that version is spent: PyPI never re-accepts a filename, so a "
                f"release of it cannot succeed.\n"
                f"           Roll FORWARD to the next version rather than trying to replace it."
            )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False, f"✓ {project} {version} is not on PyPI — nothing to collide with"
        return None, (
            f"• COULD NOT CHECK PyPI for {project} {version} (HTTP {exc.code}) — not an answer, "
            f"and not a refusal"
        )
    except Exception as exc:  # noqa: BLE001 — every network failure is "could not check"
        return None, (
            f"• COULD NOT CHECK PyPI for {project} {version} ({type(exc).__name__}: {exc}) — "
            f"not an answer, and not a refusal"
        )


@app.command("preview")
def preview(
    rev: str = _REV,
    gate: str = _GATE,
    hive: str = _HIVE,
    tag: str = typer.Option("", "--tag", help="the tag a release would push (default: v<version>)"),
    remote: str = typer.Option("origin", "--remote"),
    next_: bool = typer.Option(
        False,
        "--next",
        help="preview the version `cz bump` WOULD create instead of the pin already in "
        "pyproject — the question you have BEFORE a bump. Still read-only: nothing is written, "
        "and an undeterminable next version reports 'could not determine', never a guess",
    ),
):
    """Is the release path clear? READ-ONLY — checks are REPORTED; only a version mismatch refuses.

    The counterpart to `preflight`, and deliberately not a second copy of it. `preflight` EXITS 1
    on an unattested tree because it exists to GATE the bump; a preview that did the same would
    hide the other two answers behind the first bad one, which is the opposite of what you want
    before a one-way door. So every line here is measured and printed, and **the exit code is 0
    even when the path is not clear** — read the lines, not the status.

    * **green** — free, the same lookup `preflight` and the pre-push hook use. A miss reports
      "not attested" and names `just attest`, instead of refusing.
    * **the tag is not already on the remote** — `git ls-remote` against the ACTUAL remote,
      through the same `_ls_remote` `recovery_decision` measures with, so both keep the same
      three-way answer: on the remote / not there / COULD NOT LOOK. The third is never folded
      into the second (bh-dt2d9) — "the tag never left" is the fact bh-67utw's whole undo rule
      turns on, and assuming it is the one thing that must never happen.
    * **no conflicting published artifact** — the only check that needs the network, and it
      degrades to "could not check" on anything but a definitive 404.
    * **one version** (bh-3f1xw5) — pyproject and the Cargo `[workspace.package]` version must
      agree; this is the ONE check that exits 1 (after every line is printed), because shipping
      a wheel and a crate that disagree is not a state to proceed from. Reports "pyproject
      only" for a tree with no Cargo workspace.
    * **the artifact set** — the wheels, sdist and shim archives the version publishes (A12),
      from `release_artifacts.expected_artifacts`. Listed, not measured.

    **WHICH VERSION IT ANSWERS ABOUT (bh-k5te9).** The pin comes from pyproject, which is the
    version ALREADY SHIPPED until `cz bump` runs — so before a bump the honest answer is two ✗
    marks that mean "you already released that one", and read as failures. Two things fix that
    and they compose: when the pin's tag AND artifact are both already out there and a bump is
    pending, the report LEADS with that state instead of with the two marks; and `--next` asks
    about the version `cz bump` would create, which is the question the ladder position implies.
    `--next` shares `just bump-preview`'s lookup (`scripts/next-version.sh`) rather than running
    its own, which is what makes it a superset of that recipe instead of a second opinion.

    Establishes no verdict, pushes no ref, writes nothing — `--next` included. Exit 1 only on the
    version mismatch; exit 3 only when there is no clone to read at all, because then nothing was
    measured."""
    try:
        main = registry.hive_dir_for(config.load(), hive)
    except Exception as exc:  # noqa: BLE001 — no clone ⇒ nothing was measured at all
        typer.echo(
            f"✗ COULD NOT MEASURE: no clone to preview from ({type(exc).__name__}: {exc}).",
            err=True,
        )
        raise typer.Exit(UNMEASURABLE) from exc

    name, pin = _project_pin(main)
    crate = _cargo_pin(main)
    # A Cargo-only tree (bh-g4ac8) has no [project] version: the workspace version stands in.
    cargo_only = not pin and bool(crate)
    if cargo_only:
        pin = crate or ""
    version, note = pin, ""
    if next_:
        version = _next_version(main)
        note = (
            f"  next     ✓ {version} — what `cz bump` would create from the commits since "
            f"{pin or 'the last bump'}\n"
            f"           commitizen's own number, through the `scripts/next-version.sh` that\n"
            f"           `just bump-preview` runs — not computed here, not written anywhere"
            if version
            else (
                "  next     • COULD NOT DETERMINE the next version — no commits to bump, no "
                "`cz`, or not a repo with scripts/next-version.sh\n"
                "           NOT a guess and NOT a refusal; the checks below have no version to "
                "ask about"
            )
        )
    tag = tag or (f"v{version}" if version else "")

    # STREAM THE HEADER (bh-ulwck). Everything above is local (pyproject + at most one call to
    # `cz bump`'s dry run, via `_next_version`, for the version THIS invocation asked to
    # preview) — print it now, before the two checks below that actually pay for the network:
    # `git ls-remote` and a PyPI request, plus a SECOND call to `_next_version` that only fires
    # on the already-shipped path (below). A slow or unreachable PyPI must not leave the command
    # looking hung.
    typer.echo(
        f"release preview{' --next' if next_ else ''} — {rev} → {remote}"
        f"{f', tag {tag}' if tag else ''}\n"
        f"  READ-ONLY: nothing below establishes a verdict or pushes a ref; only a version "
        f"mismatch refuses."
    )
    if note:
        typer.echo(note)

    # MEASURE, THEN PRINT THE REST (bh-k5te9). The "you are already on the released version"
    # state is only knowable once the tag and artifact answers are in, and it has to be read
    # BEFORE them — two ✗ marks that mean "already shipped" read as "blocked" when they lead. So
    # this part still can't stream line-by-line as it resolves: the banner that summarizes tag +
    # artifact has to print before either of their own lines, which means both must be measured
    # (silently) first. What moved is only the header above — it no longer waits on any of this.
    if not tag:
        tag_already, tag_line = (
            False,
            "  tag      • no tag to check — "
            + (
                "no next version to check"
                if next_
                else "no version readable — set pyproject [project].version or Cargo "
                "[workspace.package].version, or pass --tag"
            ),
        )
    else:
        rc, lines = _ls_remote(main, remote, f"refs/tags/{tag}")
        if rc != 0:
            tag_already, tag_line = (
                False,
                f"  tag      • COULD NOT MEASURE whether {tag} is on {remote} (`git ls-remote` "
                f"exited {rc})\n"
                f"           this is NOT 'the tag never left' — check by hand: "
                f"git ls-remote --tags {remote} {tag}",
            )
        elif lines:
            tag_already, tag_line = (
                True,
                f"  tag      ✗ {tag} IS ALREADY ON {remote} — measured, "
                f"{lines[0].split()[0][:12]}\n"
                f"           a published tag is never moved or deleted; roll FORWARD to the next "
                f"version ({config.BINARY_ALIAS} release recover)",
            )
        else:
            tag_already, tag_line = (
                False,
                f"  tag      ✓ {tag} is not on {remote} — measured, the release is still "
                f"fully reversible",
            )

    if not (name and version):
        art_already, art_line = (
            False,
            ("  artifact • could not check — no [project] name/version to ask PyPI about"),
        )
    else:
        published, why = _published_artifact(name, version)
        art_already, art_line = published is True, f"  artifact {why}"

    # Both already out there ⇒ this is a SHIPPED version, and the only useful thing to say is
    # which command moves off it. Only when a bump is actually pending: `cz` finding nothing to
    # bump (or being unavailable) is "could not determine", and this must never claim otherwise.
    lead = ""
    if not next_ and tag_already and art_already:
        nxt = _next_version(main)
        if nxt and nxt != pin:
            lead = (
                f"  ⚠ YOU ARE ON THE RELEASED VERSION v{pin} — the ✗ marks below mean ALREADY "
                f"SHIPPED, not blocked.\n"
                f"    Run `just bump` first (it would create {nxt}), then re-run this.\n"
                f"    Or ask about that version now, without bumping: "
                f"`just release-preview --next`"
            )

    ok, detail = _check_release(rev, hive, gate, "REPORTED HERE, not enforced")

    for line in (lead, f"  green    {detail}"):
        if line:
            typer.echo(line)
    if not ok:
        typer.echo("           → not attested — run `just attest` (`just bump` would refuse)")
    typer.echo(tag_line)
    typer.echo(art_line)
    versions_line, mismatch = (
        (f"  versions • Cargo workspace only ({crate}) — no pyproject version", False)
        if cargo_only
        else _versions_line(pin, crate)
    )
    typer.echo(versions_line)
    if version and (name == "beadhive" or (main / "crates" / "beadhive").is_dir()):
        for line in _artifacts_lines(version):
            typer.echo(line)
    if mismatch:
        raise typer.Exit(REFUSED)
