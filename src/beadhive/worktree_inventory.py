"""Managed-worktree inventory, classification, and status presentation.

The pure lifecycle classifier stays in :mod:`beadhive.wt_status`. Implementations live here;
:mod:`beadhive.worktree` remains the stable facade and collaborator patch boundary.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import replace
from pathlib import Path

import typer

from beadhive_worktrees import (
    build_inventory_payload as _pkg_build_inventory_payload,
)
from beadhive_worktrees import (
    classify_entries_concurrently,
    flag_legacy_root,
)
from beadhive_worktrees import (
    compute_digest as _inventory_digest,
)
from beadhive_worktrees import (
    ordered_statuses as _pkg_ordered_statuses,
)
from beadhive_worktrees import (
    resolve_batch_evidence as _pkg_resolve_batch_evidence,
)
from beadhive_worktrees import (
    status_tags as _pkg_status_tags,
)
from beadhive_worktrees.policy import bead_state

from . import (  # noqa: F401 - bd is a compatibility patch seam
    bd,
    jsonout,
    precious,
    registry,
    worktree_state_adapters,
    wt_status,
)
from .config_consumer_ports import work_settings as config
from .identity import workspace_identity
from .modules.worktrees import (
    CallbackWorktreeInventory,
    WorktreeInventoryRequest,
    WorktreeInventoryService,
    WorktreeStatusRequest,
)


def _bead_state_lookup():
    """The composed `BeadStateLookup` (bh-qdezo.5), read at call time so a consumer-boundary
    substitution of `worktree_state_adapters.BEAD_STATE_LOOKUP` reaches every read (bh-qdezo.9).
    The routed `BeadsSession` adapter and its explicitly configured argv fallback replace only
    that composition, never the classification policy they feed."""
    return worktree_state_adapters.BEAD_STATE_LOOKUP


def _facade():
    from . import worktree

    return worktree


def _call_facade(name, *args, **kwargs):
    return getattr(_facade(), name)(*args, **kwargs)


_CLASSIFY_MAX_WORKERS = _facade()._CLASSIFY_MAX_WORKERS
_STORE_PROBE_CACHE = _facade()._STORE_PROBE_CACHE
_BOX_PIPE = _facade()._BOX_PIPE
_BOX_BRANCH = _facade()._BOX_BRANCH
_BOX_LAST = _facade()._BOX_LAST
_BOX_SPACE = _facade()._BOX_SPACE

_INVENTORY_SCHEMA_VERSION = 1
_INVENTORY_DEFAULT_LIMIT = 50


def _ref_sha(*args, **kwargs):
    return _call_facade("_ref_sha", *args, **kwargs)


def _managed_for_entry(*args, **kwargs):
    return _call_facade("_managed_for_entry", *args, **kwargs)


def managed(*args, **kwargs):
    return _call_facade("managed", *args, **kwargs)


def _emit(*args, **kwargs):
    return _call_facade("_emit", *args, **kwargs)


def _worktree_branch(*args, **kwargs):
    return _call_facade("_worktree_branch", *args, **kwargs)


def unregistered_worktrees(*args, **kwargs):
    return _call_facade("unregistered_worktrees", *args, **kwargs)


def list_cmd(*args, **kwargs):
    return _call_facade("list_cmd", *args, **kwargs)


def _classify_entries(*args, **kwargs):
    return _call_facade("_classify_entries", *args, **kwargs)


def _wt_dirty(*args, **kwargs):
    return _call_facade("_wt_dirty", *args, **kwargs)


def store_probe_cache(*args, **kwargs):
    return _call_facade("store_probe_cache", *args, **kwargs)


def _store_readable(*args, **kwargs):
    return _call_facade("_store_readable", *args, **kwargs)


def _probe_store(*args, **kwargs):
    return _call_facade("_probe_store", *args, **kwargs)


def _bead_statuses_for_entry(*args, **kwargs):
    return _call_facade("_bead_statuses_for_entry", *args, **kwargs)


def _bead_disposition_relations_for_entry(*args, **kwargs):
    return _call_facade("_bead_disposition_relations_for_entry", *args, **kwargs)


def _classify_entry(*args, **kwargs):
    return _call_facade("_classify_entry", *args, **kwargs)


def _status_tags(*args, **kwargs):
    return _call_facade("_status_tags", *args, **kwargs)


def _render_status(*args, **kwargs):
    return _call_facade("_render_status", *args, **kwargs)


def _warn_untrustworthy(*args, **kwargs):
    return _call_facade("_warn_untrustworthy", *args, **kwargs)


def _status_scope(*args, **kwargs):
    return _call_facade("_status_scope", *args, **kwargs)


def _status_classifications(*args, **kwargs):
    return _call_facade("_status_classifications", *args, **kwargs)


def _ordered_statuses(*args, **kwargs):
    return _call_facade("_ordered_statuses", *args, **kwargs)


def status_rows(*args, **kwargs):
    return _call_facade("status_rows", *args, **kwargs)


def _warn_unregistered(*args, **kwargs):
    return _call_facade("_warn_unregistered", *args, **kwargs)


def _render_status_multi(*args, **kwargs):
    return _call_facade("_render_status_multi", *args, **kwargs)


def status_cmd(*args, **kwargs):
    return _call_facade("status_cmd", *args, **kwargs)


def _run_git(*args, **kwargs):
    return _call_facade("_run_git", *args, **kwargs)


def _bead_id_from_branch(*args, **kwargs):
    return _call_facade("_bead_id_from_branch", *args, **kwargs)


def bead_and_parent(*args, **kwargs):
    return _call_facade("bead_and_parent", *args, **kwargs)


def unlanded_reason(*args, **kwargs):
    return _call_facade("unlanded_reason", *args, **kwargs)


def is_merged(*args, **kwargs):
    return _call_facade("is_merged", *args, **kwargs)


def _entry_for_path(*args, **kwargs):
    return _call_facade("_entry_for_path", *args, **kwargs)


def _resolve_entry(*args, **kwargs):
    return _call_facade("_resolve_entry", *args, **kwargs)


def impl__managed_for_entry(e, root: str) -> list:
    """[(prefix, path, branch), ...] visible under `root` for ONE managed_repos entry, parsed
    from `git worktree list --porcelain`. [] when the entry has no local clone or the git call
    fails."""
    main = registry.hive_dir(e)
    if not (main / ".git").exists():
        return []
    res = _run_git(
        ["git", "-C", str(main), "worktree", "list", "--porcelain"],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        # Discovery failed: say so, so an empty status is never mistaken for "no worktrees".
        typer.echo(
            f"⚠ could not list git worktrees for {e.get('prefix')} ({main}); "
            "its managed worktrees are NOT shown — status/prune results are incomplete",
            err=True,
        )
        return []
    out: list = []
    path = brref = None
    for line in (res.stdout or "").splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree ") :]
            brref = None
        elif line.startswith("branch "):
            brref = line[len("branch ") :].removeprefix("refs/heads/")
        elif not line.strip() and path:
            _emit(out, e, root, path, brref)
            path = brref = None
    if path:
        _emit(out, e, root, path, brref)
    return out


def _read_managed(cfg):
    """[(prefix, path, branch)] for every linked worktree git has registered for a managed hive.
    ``impl__emit`` does not filter by root (git's registry is authoritative), so a worktree under
    the in-use macOS legacy $TMPDIR root is listed too; the primary root is passed only for
    parity and the legacy rows are labelled by ``flag_legacy_root`` (bh-uwlsw)."""
    root = str(config.worktrees_root().resolve())
    out = []
    for e in cfg.get("managed_repos", []) or []:
        out.extend(_managed_for_entry(e, root))
    return out


def _inventory_service(cfg=None) -> WorktreeInventoryService:
    """Typed application boundary over legacy facade-resolved readers."""
    adapter = CallbackWorktreeInventory(
        inventory_reader=lambda _hive: _read_managed(cfg if cfg is not None else config.load()),
        status_reader=_read_status_rows,
    )
    return WorktreeInventoryService(adapter)


def impl_managed(cfg):
    result = _inventory_service(cfg).inventory(WorktreeInventoryRequest())
    return [(row.hive, row.path, row.branch) for row in result.worktrees]


def impl__emit(out, entry, root, path, brref):
    # Git's registry is authoritative.  Filtering it through the *current* configured root
    # made worktrees created under a previous persistent root disappear after switching to the
    # ephemeral root.  Exclude only the primary checkout; retain every linked worktree at its
    # recorded path so status, prune, and rm all act on the same inventory.
    try:
        is_main = Path(path).resolve() == registry.hive_dir(entry).resolve()
    except OSError:
        is_main = path == str(registry.hive_dir(entry))
    if not is_main:
        out.append((str(entry["prefix"]), path, brref or "(detached)"))


def impl__worktree_branch(path) -> str:
    """The current branch of the worktree at `path` ('(detached)' when HEAD isn't on a branch)."""
    res = _run_git(
        ["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"], check=False, capture=True
    )
    branch = (res.stdout or "").strip() if res.returncode == 0 else ""
    return branch if branch and branch != "HEAD" else "(detached)"


def impl_unregistered_worktrees(cfg):
    """[(slug, leaf, path, branch)] for git worktrees under the shadow root whose repo is NOT in
    managed_repos (bh-ea1i). The status/list sweep otherwise iterates only the hive registry, so a
    repo with worktrees on disk but no registration is silently omitted. This walks the wt root
    itself (``<root>/<provider>/<org>/<repo>/<leaf>``) so such orphans are surfaced, not dropped."""
    registered = {
        (str(e.get("provider")), str(e.get("org")), str(e.get("repo")))
        for e in (cfg.get("managed_repos", []) or [])
    }
    out = []
    for root in (r.resolve() for r in config.worktrees_roots()):
        if not root.exists():
            continue
        for leaf in sorted(root.glob("*/*/*/*")):
            if not leaf.is_dir():
                continue
            parts = leaf.relative_to(root).parts
            if len(parts) != 4:
                continue
            provider, org, repo, leaf_name = parts
            if (provider, org, repo) in registered:
                continue
            if not (leaf / ".git").exists():
                continue  # a plain dir, not a linked git worktree
            out.append((f"{provider}/{org}/{repo}", leaf_name, str(leaf), _worktree_branch(leaf)))
    return out


def impl_inventory_payload(
    observations: list[dict],
    *,
    hive: str = "",
    states: tuple[str, ...] = (),
    limit: int = _INVENTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
    generated_at: int | None = None,
) -> dict:
    """Build the versioned, bounded managed-worktree contract from source observations.

    The pure fold itself — an observation has an exact ``hive_id``, its configured
    ``hive_prefix``, a coverage ``state`` (complete/partial/stale/unavailable), an optional
    ``reason`` and ``revision``, and zero or more classified ``statuses`` — is
    ``beadhive_worktrees.build_inventory_payload`` (bh-qdezo.7, moved verbatim from this
    function's former body). This wrapper only adds the ``schema_version``/``command`` envelope,
    which stays a root concern (``jsonout`` is a root module the package must never import).
    """
    payload = _pkg_build_inventory_payload(
        observations,
        hive=hive,
        states=states,
        limit=limit,
        cursor=cursor,
        generated_at=generated_at,
    )
    return jsonout.envelope("worktree list", _INVENTORY_SCHEMA_VERSION, payload)


def _inventory_observations(hive: str = "") -> list[dict]:
    """Read each scoped registered hive independently so one failed source stays partial."""
    cfg = config.load()
    entries, _unused = _status_scope(cfg, hive, [])
    root = str(config.worktrees_root().resolve())
    observations: list[dict] = []
    for entry in entries:
        hive_id = registry.hive_key(entry)
        prefix = str(entry.get("prefix", ""))
        main = registry.hive_dir(entry)
        try:
            result = _run_git(
                ["git", "-C", str(main), "worktree", "list", "--porcelain"],
                check=False,
                capture=True,
            )
        except Exception as exc:
            observations.append(
                {
                    "hive_id": hive_id,
                    "hive_prefix": prefix,
                    "state": "unavailable",
                    "reason": f"git could not enumerate the registered hive's worktrees: {exc}",
                    "revision": None,
                    "statuses": [],
                }
            )
            continue
        if result.returncode != 0:
            observations.append(
                {
                    "hive_id": hive_id,
                    "hive_prefix": prefix,
                    "state": "unavailable",
                    "reason": "git could not enumerate the registered hive's worktrees",
                    "revision": None,
                    "statuses": [],
                }
            )
            continue
        rows: list = []
        path = branch_ref = None
        for line in (result.stdout or "").splitlines():
            if line.startswith("worktree "):
                path = line[len("worktree ") :]
                branch_ref = None
            elif line.startswith("branch "):
                branch_ref = line[len("branch ") :].removeprefix("refs/heads/")
            elif not line.strip() and path:
                _emit(rows, entry, root, path, branch_ref)
                path = branch_ref = None
        if path:
            _emit(rows, entry, root, path, branch_ref)
        try:
            with store_probe_cache():
                statuses = _classify_entry(entry, rows, cfg) if rows else []
        except Exception as exc:
            observations.append(
                {
                    "hive_id": hive_id,
                    "hive_prefix": prefix,
                    "state": "unavailable",
                    "reason": f"worktree classification failed: {exc}",
                    "revision": _inventory_digest(result.stdout or ""),
                    "statuses": [],
                }
            )
            continue
        observations.append(
            {
                "hive_id": hive_id,
                "hive_prefix": prefix,
                "state": "complete",
                "reason": None,
                "revision": _inventory_digest(
                    {"porcelain": result.stdout or "", "statuses": [s.as_dict() for s in statuses]}
                ),
                "statuses": statuses,
            }
        )

    # Hub inventory must not claim exact fleet counts while managed-shaped worktrees exist for
    # an unregistered repository.  The human command already warns about these rows; the machine
    # contract represents the same gap as partial coverage rather than silently returning a
    # plausible smaller total.  A hive-scoped read intentionally excludes unrelated orphans.
    if not hive:
        ident = workspace_identity()
        cwd = Path.cwd()
        try:
            under_worktrees = config.root_containing(cwd) is not None
        except OSError:
            under_worktrees = False
        registered_cwd = False
        if ident is not None:
            registered_cwd = any(
                registry.entry_triplet(entry) == ident
                for entry in cfg.get("managed_repos", []) or []
            )
        elif under_worktrees:
            try:
                _entry_for_path(cfg, cwd)
            except SystemExit:
                pass
            else:
                registered_cwd = True
        if not registered_cwd:
            by_slug: dict[str, list] = {}
            for row in unregistered_worktrees(cfg):
                by_slug.setdefault(row[0], []).append(row)
            for slug, rows in sorted(by_slug.items()):
                observations.append(
                    {
                        "hive_id": slug,
                        "hive_prefix": slug,
                        "state": "partial",
                        "reason": "managed worktrees exist for an unregistered repository",
                        "revision": _inventory_digest(rows),
                        "statuses": [],
                    }
                )
    return observations


def impl_list_cmd(
    *,
    as_json: bool = False,
    hive: str = "",
    states: tuple[str, ...] = (),
    limit: int = _INVENTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
):
    if as_json:
        try:
            payload = impl_inventory_snapshot_payload(
                hive=hive,
                states=states,
                limit=limit,
                cursor=cursor,
            )
        except ValueError as exc:
            typer.echo(f"\u2717 {exc}", err=True)
            raise typer.Exit(2) from exc
        jsonout.emit(payload)
        return
    cfg = config.load()
    rows = managed(cfg)
    unreg = unregistered_worktrees(cfg)
    if not rows and not unreg:
        typer.echo("no managed worktrees")
        return
    for prefix, path, br in rows:
        typer.echo(f"{prefix}\t{br}\t{path}")
    for slug, _leaf, path, br in unreg:
        typer.echo(f"{slug}\t{br}\t{path}")
    if unreg:
        _warn_unregistered(unreg)


def impl_inventory_snapshot_payload(
    *,
    hive: str = "",
    states: tuple[str, ...] = (),
    limit: int = _INVENTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
    generated_at: int | None = None,
) -> dict:
    """Read and project the live inventory through the public machine contract.

    Composite read-only views use this seam instead of reaching into the observation collector.
    It has exactly the same coverage, revision, bounds, and cursor semantics as
    ``bh worktree list --json`` and performs no cleanup or lifecycle mutation.
    """

    return impl_inventory_payload(
        _inventory_observations(hive),
        hive=hive,
        states=states,
        limit=limit,
        cursor=cursor,
        generated_at=generated_at,
    )


def impl__classify_entries(
    cfg,
    entries: list,
    rows_by_prefix: dict[str, list],
    on_complete=None,
) -> dict[str, list]:
    """Classify populated hives concurrently, optionally reporting each completed hive.

    The concurrency scheduling itself — job selection, the single-job fast path, and the
    ThreadPoolExecutor fan-out with keyed (not completion-ordered) results — is
    ``beadhive_worktrees.classify_entries_concurrently`` (bh-qdezo.7, moved verbatim). Root
    supplies ``classify_one``: each worker owns its own :func:`store_probe_cache` context, since
    cache entries are per main-clone path and ContextVars do not propagate their values into new
    threads — no two workers classify one hive, which preserves the one-probe-per-hive command
    contract.
    """

    def classify_one(entry, entry_rows):
        with store_probe_cache():
            return _classify_entry(entry, entry_rows, cfg)

    return classify_entries_concurrently(
        entries,
        rows_by_prefix,
        classify_one,
        on_complete=on_complete,
        max_workers=_CLASSIFY_MAX_WORKERS,
    )


def impl__wt_dirty(path: str) -> bool:
    """True iff the worktree has uncommitted changes beyond bead-store JSONL exports, or if that
    cannot be told: a removal path asks, so a git that fails or cannot be read is never clean.

    Runs ``git status --porcelain`` directly in the worktree directory (with explicit flags: the
    user's config can hide untracked files and submodule changes) — the only reliable
    approach for linked worktrees, since the main clone's ``RepoMetadata.branches`` dirty flag
    only reflects the main clone's checked-out branch.  ``core.quotepath`` is set so a name that
    is not UTF-8 arrives as an escape.  A path that does not exist holds nothing and is clean.
    """
    try:
        from . import hive

        try:
            os.stat(path)
        except FileNotFoundError:
            return False
        status = ["git", "-C", path, "-c", "core.quotepath=true", "status", "--porcelain"]
        if hive._jsonl_is_authoritative(path):
            flags = ["--untracked-files=normal", "--ignore-submodules=none"]
        else:
            # A legacy branch can still track exported JSONL even after the hive's main branch
            # stops tracking it. Exclude only files directly under .beads; --no-renames leaves a
            # deleted source visible if an operator moves a real file into that directory.
            flags = [
                "--no-renames",
                "--untracked-files=all",
                "--ignore-submodules=none",
                "--",
                ".",
                ":(top,exclude,glob).beads/*.jsonl",
            ]
        res = _run_git([*status, *flags], check=False, capture=True)
        return res.returncode != 0 or bool((res.stdout or "").strip())
    except Exception:  # noqa: BLE001 — in doubt, keep the tree
        return True


@contextlib.contextmanager
def impl_store_probe_cache():
    """Resolve each hive's store readability ONCE for the duration of this block (bh-ioub2).

    A CONTEXT rather than a process-lifetime memo, and the distinction is the point.
    ``worktree status``'s own help promises it "repopulates fresh metadata before classifying —
    the pre-flight never uses stale data"; a memo that outlived the command would quietly break
    exactly that promise inside a long-lived process (`bh mcp serve` holds one for days). Scoping
    it to the caller keeps the guarantee — one probe per command, never across commands — the
    same way `bd.strict_reads` scopes strictness to a surface rather than a call site.

    THE COST IT REMOVES, measured shape: `retire.teardown_worktrees` calls `worktree.remove` once
    per worktree, and each removal's UNKNOWN preflight re-asked the SAME hive whether its store
    could be read. Retiring the 28-worktree agentguides/runtime hive — the hive that motivated
    bh-167s0 — therefore paid 28 store probes for one hive-level fact, against a store that is by
    that bead's own premise either slow or refusing. An unbounded `bd` call in a loop is the
    shape bh-toitp exists to eliminate; this is that shape, introduced by the fix next door.
    """
    token = _STORE_PROBE_CACHE.set({})
    try:
        yield
    finally:
        _STORE_PROBE_CACHE.reset(token)


def impl__store_readable(main: Path) -> str:
    """ "" iff this hive's bead store answers with real issues; otherwise WHY it does not.

    THE PRE-FLIGHT'S OWN PRE-FLIGHT (bh-167s0).  ``worktree status`` promises it "repopulates
    fresh metadata before classifying — the pre-flight never uses stale data", and then accepted
    an unreadable bead store without a word.  A per-bead miss cannot tell the two causes apart:
    on the hive that produced this bead, ``bd show <id>`` came back EMPTY WITH EXIT 0 for every
    id, because bd's schema-fork guard was refusing to open the database — identical on the wire
    to "no such bead".  So the store is asked once, up front, and every subsequent miss is read
    in that light.

    ``bd list`` rather than a bead lookup on purpose: the question is whether the store answers
    AT ALL, and a store holding zero issues is the measured signature of the schema-fork guard
    (``issues=0  schema_blocked=1`` on three of the four agentguides hives, while the fourth
    answered 102).  It is deliberately NOT fatal — an empty store is a legitimate state for a
    fresh hive, and the caller's job is to stop CLASSIFYING confidently, not to refuse to run.

    Memoized per main-clone path inside a :func:`store_probe_cache` block, and only there — see
    that function for why the scope is the command rather than the process.
    """
    cache = _STORE_PROBE_CACHE.get()
    if cache is not None and str(main) in cache:
        return cache[str(main)]
    reason = _probe_store(main)
    if cache is not None:
        cache[str(main)] = reason
    return reason


def impl__probe_store(main: Path) -> str:
    """The uncached probe itself — split out so the memo above is obviously a memo and nothing
    more, and so a test can count invocations of the thing that actually shells out.

    The read itself and its message texts are :func:`beadhive_worktrees.policy.bead_state.
    store_reason` (bh-qdezo.5) — this wrapper supplies the one argv-era ``BeadStateLookup``
    adapter (:mod:`beadhive.worktree_state_adapters`) at composition time."""
    return bead_state.store_reason(_bead_state_lookup(), main)


def impl__bead_statuses_for_entry(
    entry,
    rows: list[tuple[str, str, str]],
) -> tuple[dict[str, str], dict[str, str], dict[str, str], str]:
    """Fetch bead statuses and close_reasons for every bead id in ``rows`` for this entry.

    The bead id is parsed from the real ``wt/bead/<type>/<id>`` branch ref in each row via
    :func:`_bead_id_from_branch` — this preserves dots that the sanitized directory leaf converts
    to dashes (the same fix as ``bead_and_parent``).  Non-bead worktrees are skipped.  Resolving
    ids from branch names is naming policy that stays here; the per-id store read itself is
    :func:`beadhive_worktrees.policy.bead_state.bead_states` (bh-qdezo.5), behind the
    ``BeadStateLookup`` port.

    Returns ``(statuses, close_reasons, unknown_reasons, store_reason)``.  ``close_reasons``
    holds the AGF lifecycle close_reason (e.g. ``"merged"``, ``"molecule landed"``) — without a
    landed one, ``unlanded_reason`` does not trust the merge or tip recorded on the bead.

    ``unknown_reasons`` / ``store_reason`` are bh-167s0: an id that does not resolve is reported
    WITH ITS REASON rather than silently becoming an empty status the classifier reads as "open".
    """

    main = registry.hive_dir(entry)
    store_reason = _store_readable(main)
    bead_ids: list[str] = []
    seen: set[str] = set()
    for _, _path, branch in rows:
        bead_id = _bead_id_from_branch(branch)
        if bead_id and bead_id not in seen:
            seen.add(bead_id)
            bead_ids.append(bead_id)
    return bead_state.bead_states(_bead_state_lookup(), main, bead_ids, store_reason)


def impl__bead_disposition_relations_for_entry(
    entry,
    bead_close_reasons: dict[str, str],
) -> dict[str, frozenset[tuple[str, str]]]:
    """Read the graph edges promised by authoritative terminal-disposition records.

    The policy — parsing the close_reason codec and matching the promised dependency edge — is
    :mod:`beadhive_worktrees.policy.bead_state` (bh-qdezo.5), behind the ``BeadStateLookup``
    port. Resolving this entry's ``main`` clone path is deferred until there is at least one
    disposition to confirm, preserving the argv-era short-circuit that skips it entirely when
    ``bead_close_reasons`` carries no retained/superseded record.
    """
    dispositions = bead_state.dispositions_needing_evidence(bead_close_reasons)
    if not dispositions:
        return {}
    main = registry.hive_dir(entry)
    return bead_state.disposition_relations(_bead_state_lookup(), main, dispositions)


def _batch_evidence_for_entry(
    entry,
    rows: list[tuple[str, str, str]],
    integration: str,
) -> dict[str, wt_status.BatchEvidence]:
    """Resolve exact batch-label membership and one shared parent from one bounded snapshot.

    The matching/evidence policy itself is ``beadhive_worktrees.resolve_batch_evidence``
    (bh-qdezo.7, moved verbatim). Root still owns resolving this hive's ``main`` clone path
    (registry lookup) and supplying ``integration_base_fn`` — walking a bead's integration base
    is branch/history mechanics explicitly out of the package's scope (bh-7oo93.8). The
    no-batch-branches short circuit is repeated here (cheap, no I/O) so a caller with no batch
    rows never resolves ``main`` at all — some callers pass a bare ``{"prefix": ...}`` entry
    with no registry-resolvable identity when there is nothing to look up.
    """
    if not any(
        branch.startswith("wt/batch/") and branch.removeprefix("wt/batch/")
        for _prefix, _path, branch in rows
    ):
        return {}
    main = registry.hive_dir(entry)
    return _pkg_resolve_batch_evidence(
        entry,
        rows,
        integration,
        lookup=_bead_state_lookup(),
        main=main,
        integration_base_fn=lambda e, bead_id, integ: _facade().integration_base(e, bead_id, integ),
    )


def impl__gone_rows(entry, rows) -> dict[str, list]:
    """The rows whose folder is gone, each with what its record holds (nothing: ``[]``)."""
    from . import worktree_cleanup

    found = {}
    for _, path, _ in rows:
        if records := worktree_cleanup._gone_records(entry, path):
            loss = worktree_cleanup._records_loss(registry.hive_dir(entry), records)
            why = loss.describe()
            label = "record of a gone folder"
            held = precious.PreciousFile(label, 0, "precious", None, why)
            found[path] = [held] if loss else []
    return found


def _held_record(st):
    """A held record is HELD whatever its bead says; UNKNOWN stays, it taints the whole run."""
    if st.classification == wt_status.WtClassification.UNKNOWN:
        return replace(st, safe=False)
    return replace(st, classification=wt_status.WtClassification.HELD, safe=False)


def impl__classify_entry(
    entry,
    rows: list[tuple[str, str, str]],
    cfg,
) -> list:
    """Classify all managed worktrees for one hive entry.

    Repopulates fresh metadata (ttl=0), assembles this hive's bead-state / dirty / precious /
    batch-evidence facts (registry, config, and git reads that stay root-shaped per bh-qdezo.5's
    own scope note), calls ``wt_status.classify`` directly (``beadhive.worktree`` is the
    established patch boundary existing tests target — this call is intentionally NOT routed
    through the package so that seam survives unchanged), then applies the ``legacy_root`` flag
    through ``beadhive_worktrees.flag_legacy_root`` (bh-qdezo.7, moved verbatim). Returns a list
    of ``WtStatus`` objects.
    """
    from . import metadata

    key = registry.hive_key(entry)
    meta_map = metadata.read_fleet(cfg, [key], ttl=0)
    meta = meta_map.get(key)
    meta_branches = meta.branches if meta else []

    integration = config.integration_branch(cfg, entry)
    batch_evidence = _batch_evidence_for_entry(entry, rows, integration)
    bead_statuses, bead_close_reasons, unknown_reasons, store_reason = _bead_statuses_for_entry(
        entry, rows
    )
    disposition_relations = _bead_disposition_relations_for_entry(entry, bead_close_reasons)
    gone = impl__gone_rows(entry, rows)  # no folder to scan: the record answers
    dirty_by_path = {path: path not in gone and _wt_dirty(path) for _, path, _ in rows}
    precious_by_path = {
        path: gone[path] if path in gone else precious.scan_worktree(path, config, cfg, entry)
        for _, path, _ in rows
    }

    # Read before anything is classified, so prune can refuse a branch that moved since.
    main = registry.hive_dir(entry)
    tips = {branch: _ref_sha(main, f"refs/heads/{branch}") for _, _, branch in rows}
    unlanded: dict[str, str] = {}

    # Closures capture the full entry so bead_and_parent / is_merged / unlanded_reason receive
    # the correct provider/org/repo context; the classify signature's `entry` param is ignored.
    def _merged_fn(_e, branch, base):
        return is_merged(entry, branch, base)

    def _parent_fn(_e, path, integ, br=""):
        return bead_and_parent(entry, path, integ, br)

    def _landed_fn(_e, branch, base, close_reason):
        unlanded[branch] = unlanded_reason(entry, branch, base, close_reason)
        return not unlanded[branch]

    statuses = wt_status.classify(
        hive_prefix=str(entry.get("prefix", "")),
        managed_rows=rows,
        meta_branches=meta_branches,
        bead_statuses=bead_statuses,
        dirty_by_path=dirty_by_path,
        precious_by_path=precious_by_path,
        is_merged_fn=_merged_fn,
        parent_fn=_parent_fn,
        integration=integration,
        is_landed_fn=_landed_fn,
        bead_close_reasons=bead_close_reasons,
        bead_unknown_reasons=unknown_reasons,
        store_unreadable_reason=store_reason,
        bead_disposition_relations=disposition_relations,
        batch_evidence=batch_evidence,
    )
    statuses = [
        replace(st, tip=tips.get(st.branch, ""), unlanded_reason=unlanded.get(st.branch, ""))
        for st in statuses
    ]
    statuses = [_held_record(st) if gone.get(st.path) else st for st in statuses]
    return flag_legacy_root(statuses, config.worktrees_root(cfg))


def impl__status_tags(st) -> str:
    """The trailing tag run on one rendered row — ``beadhive_worktrees.status_tags``
    (bh-qdezo.7, moved verbatim; see that function's docstring for the bh-167s0 rationale)."""
    return _pkg_status_tags(st)


def impl__render_status(statuses: list, header: str = "") -> None:
    """Render a list of WtStatus entries as a text tree to stdout.

    Format::

        <header>          (omitted when empty)
        ├─ <leaf>  [<branch>]  <CLASSIFICATION>  <merged>  SAFE
        └─ <leaf>  [<branch>]  <CLASSIFICATION>

    Box-drawing prefixes only; no rich / colour.
    """
    if header:
        typer.echo(header)
    for i, st in enumerate(statuses):
        prefix = _BOX_LAST if i == len(statuses) - 1 else _BOX_BRANCH
        mark = "? " if str(st.classification) == "unknown" else ""
        typer.echo(
            f"{prefix}{mark}{st.leaf}  [{st.branch}]  {st.classification.upper()}{_status_tags(st)}"
        )


def impl__warn_untrustworthy(statuses: list) -> None:
    """Say plainly, per hive, that these classifications cannot back a removal decision.

    bh-167s0's third acceptance criterion, and the reason the bead is P1 rather than cosmetic:
    an operator asking "can I archive this?" was told 16 worktrees were ACTIVE and reasonably
    concluded there was live work.  The rows are not merely wrong — they are UNKNOWABLE from
    here, and one bad row poisons the hive's whole answer, because whatever stopped that bead
    resolving stopped nothing else being confirmed either.
    """
    by_hive: dict[str, list] = {}
    for s in wt_status.untrustworthy(statuses):
        by_hive.setdefault(s.hive, []).append(s)
    for hive, rows in by_hive.items():
        typer.echo(
            f"\n⚠ {hive}: {len(rows)} worktree(s) UNKNOWN — the bead could not be resolved, so "
            f"this hive's classifications are NOT a basis for a removal decision.",
            err=True,
        )
        for reason in sorted({r.unknown_reason for r in rows if r.unknown_reason}):
            typer.echo(f"    {reason}", err=True)
        typer.echo(
            "  `prune` will refuse this hive and `rm` will refuse these rows until it resolves.",
            err=True,
        )


def impl__status_scope(cfg, hive: str, all_rows: list) -> tuple:
    """Resolve which managed_repos entries — and their pre-grouped rows — are in scope for
    `status_rows`'s `hive` argument. See `status_rows`'s docstring for the scoping rules.
    Returns `(entries, rows_by_prefix)`."""
    if hive:
        entry = _resolve_entry(cfg, hive)
        target_prefix = str(entry.get("prefix", ""))
        return [entry], {target_prefix: [r for r in all_rows if r[0] == target_prefix]}

    # Try to resolve from cwd; fall through to all-hives on failure
    ident = workspace_identity()
    cwd = Path.cwd()
    try:
        under_wts = config.root_containing(cwd) is not None
    except OSError:
        under_wts = False

    entry_from_cwd = None
    if ident is not None:
        provider, org, repo = ident
        for e in cfg.get("managed_repos", []) or []:
            if registry.entry_triplet(e) == (provider, org, repo):
                entry_from_cwd = e
                break
    elif under_wts:
        try:
            entry_from_cwd = _entry_for_path(cfg, cwd)
        except SystemExit:
            entry_from_cwd = None

    if entry_from_cwd is not None:
        target_prefix = str(entry_from_cwd.get("prefix", ""))
        return [entry_from_cwd], {target_prefix: [r for r in all_rows if r[0] == target_prefix]}

    # Hub scope: all managed hives
    entries = list(cfg.get("managed_repos", []) or [])
    rows_by_prefix: dict = {}
    for r in all_rows:
        rows_by_prefix.setdefault(r[0], []).append(r)
    return entries, rows_by_prefix


def impl__status_classifications(hive: str = "", on_complete=None) -> tuple:
    """Load status inputs and classify their populated hives.

    ``on_complete`` receives ``(prefix, statuses)`` in completion order.  It is used only by the
    human multi-hive CLI path; structured callers collect the returned mapping and retain entry
    order.
    """
    cfg = config.load()
    all_rows = managed(cfg)  # [(prefix, path, branch), ...]
    entries, rows_by_prefix = _status_scope(cfg, hive, all_rows)
    return cfg, entries, _classify_entries(cfg, entries, rows_by_prefix, on_complete=on_complete)


def impl__ordered_statuses(entries: list, statuses_by_prefix: dict[str, list]) -> list:
    """Flatten completed classifications in managed-repository order, never finish order —
    ``beadhive_worktrees.ordered_statuses`` (bh-qdezo.7, moved verbatim)."""
    return _pkg_ordered_statuses(entries, statuses_by_prefix)


def _read_status_rows(hive: str = "") -> list:
    """Return the ``WtStatus`` list for managed worktrees — Typer-free core.

    Repopulates fresh metadata before classifying — never uses stale data.
    Scoping mirrors ``status_cmd``:
      - ``hive`` → that hive only.
      - No ``hive`` and cwd is inside a hive → that hive.
      - No ``hive`` and not in a hive (hub) → all managed hives.

    Called by both ``status_cmd`` (the Typer command) and the MCP
    ``beadhive://worktree/list`` resource.
    """
    _cfg, entries, statuses_by_prefix = _status_classifications(hive)
    return _ordered_statuses(entries, statuses_by_prefix)


def impl_status_rows(hive: str = "") -> list:
    result = _inventory_service().status(WorktreeStatusRequest(hive))
    return impl__with_bindings(list(result.rows))


def impl__with_bindings(statuses: list, cache: dict | None = None) -> list:
    """Attach each row's verified presentation-binding state (bh-cb4jo.2).

    Only rows with a recorded binding cost a presenter call; the rest read one local Git config
    key and stay ``bindings=()``. Binding state is reported, never folded into classification.
    ``cache`` (keyed by path) lets one command verify each worktree once.
    """
    from . import worktree_binding_reconcile

    cache = {} if cache is None else cache
    rows = []
    for st in statuses:
        if st.path not in cache:
            cache[st.path] = worktree_binding_reconcile.binding_states(st.path)
        states = cache[st.path]
        rows.append(replace(st, bindings=states) if states else st)
    return rows


def impl__warn_binding_gaps(statuses: list) -> None:
    """Name every worktree whose presentation binding needs repair, and the one repair route."""
    gapped = [s for s in statuses if getattr(s, "binding_gaps", ())]
    unverified = [
        s
        for s in statuses
        if any(item.state == "unverified" for item in getattr(s, "bindings", ()))
    ]
    if gapped:
        typer.echo(
            f"\n⚠ {len(gapped)} worktree(s) have a presentation-binding gap "
            f"(present-but-unbound, bound-but-missing, or stale) — repair with "
            f"`{config.BINARY_ALIAS} worktree rebind` (the next herdr launch also re-binds):",
            err=True,
        )
        for s in gapped:
            typer.echo(f"    {s.hive}  {s.leaf}  {', '.join(s.binding_gaps)}", err=True)
    if unverified:
        typer.echo(
            f"⚠ {len(unverified)} worktree binding(s) could not be verified — the presenter is "
            "unavailable; their state is unknown, not bound.",
            err=True,
        )


def impl__warn_unregistered(unreg) -> None:
    """Surface unregistered repos that have on-disk managed worktrees (bh-ea1i) — a warning so they
    are never silently omitted from status/list. Lists the repo slug + each orphaned worktree."""
    repos = sorted({slug for slug, *_ in unreg})
    typer.echo(
        f"⚠ {len(unreg)} managed worktree(s) under unregistered repo(s) {', '.join(repos)} — "
        f"register with `{config.BINARY_ALIAS} hive add` to include them fully",
        err=True,
    )
    for slug, leaf, path, br in unreg:
        typer.echo(f"    {slug}  {leaf}  [{br}]  {path}", err=True)


def impl__render_status_multi(by_hive: dict) -> None:
    """Nested tree-with-hive-headers rendering `status_cmd` uses when statuses span >1 hive."""
    hive_keys = list(by_hive)
    for ri, hive_label in enumerate(hive_keys):
        statuses = by_hive[hive_label]
        is_last_hive = ri == len(hive_keys) - 1
        hive_prefix = _BOX_LAST if is_last_hive else _BOX_BRANCH
        typer.echo(f"{hive_prefix}{hive_label}")
        for i, st in enumerate(statuses):
            indent = _BOX_SPACE if is_last_hive else _BOX_PIPE
            node = _BOX_LAST if i == len(statuses) - 1 else _BOX_BRANCH
            mark = "? " if str(st.classification) == "unknown" else ""
            typer.echo(
                f"{indent}{node}{mark}{st.leaf}  [{st.branch}]  {st.classification.upper()}"
                f"{_status_tags(st)}"
            )


def impl_status_cmd(hive: str = "", as_json: bool = False) -> None:
    """Render per-worktree status for one hive (--hive/-r) or all managed hives.

    Repopulates fresh metadata before classifying — the pre-flight never uses stale data.
    Scoping:
      - ``--hive <id>`` → that hive only.
      - No ``--hive`` and cwd is inside a hive → that hive.
      - No ``--hive`` and not in a hive (hub) → all managed hives.
    """
    import json as _json

    # Streaming is only for the all-hive human view.  JSON is intentionally collected first so
    # consumers retain its deterministic managed-repository ordering, and the established
    # single-hive rendering remains byte-for-byte the same.
    cfg = config.load()
    all_rows = managed(cfg)
    try:
        entries, rows_by_prefix = _status_scope(cfg, hive, all_rows)
    except registry.FleetEntryError as exc:
        # bh-n2gj1: refuse (never drop the entry from the scope) with a named, clean error.
        typer.echo(f"\u2717 {exc}", err=True)
        raise typer.Exit(1) from exc
    populated_entries = [
        entry for entry in entries if rows_by_prefix.get(str(entry.get("prefix", "")), [])
    ]
    stream_multi = not as_json and len(populated_entries) > 1

    binding_cache: dict = {}

    def render_completed_hive(prefix: str, statuses: list) -> None:
        # Render a complete one-hive tree immediately.  The standalone tree deliberately uses
        # the same renderer and therefore keeps its hierarchy, UNKNOWN marking, and SAFE tags;
        # only section order now follows completion order.
        _render_status_multi({prefix: impl__with_bindings(statuses, binding_cache)})

    statuses_by_prefix = _classify_entries(
        cfg,
        entries,
        rows_by_prefix,
        on_complete=render_completed_hive if stream_multi else None,
    )
    all_statuses = impl__with_bindings(
        _ordered_statuses(entries, statuses_by_prefix), binding_cache
    )
    unreg = unregistered_worktrees(cfg) if not hive else []

    if as_json:
        typer.echo(_json.dumps([s.as_dict() for s in all_statuses], indent=2))
        # …and on stderr for the JSON reader too. The payload carries `classification:
        # "unknown"` and its `unknown_reason`, but a consumer that only counts `active` sees a
        # plausible answer either way — the same shape bh-fzh4h closed for the MCP surface.
        _warn_untrustworthy(all_statuses)
        impl__warn_binding_gaps(all_statuses)
        if unreg:
            _warn_unregistered(unreg)
        return

    if not all_statuses:
        if unreg:
            _warn_unregistered(unreg)
        else:
            typer.echo("no managed worktrees")
        return

    if not stream_multi:
        # Group by hive for the tree header when covering multiple hives.  In streaming mode,
        # each completed section has already been rendered by the callback above.
        by_hive: dict[str, list] = {}
        for s in all_statuses:
            by_hive.setdefault(s.hive, []).append(s)

        if len(by_hive) == 1:
            # Single-hive: show a flat tree with no hive header
            hive_label, statuses = next(iter(by_hive.items()))
            typer.echo(f"worktrees: {hive_label}")
            _render_status(statuses)
        else:
            # Multi-hive: nest under a hive header line
            _render_status_multi(by_hive)

    _warn_untrustworthy(all_statuses)
    impl__warn_binding_gaps(all_statuses)

    if unreg:
        _warn_unregistered(unreg)
