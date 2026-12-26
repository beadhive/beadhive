"""Claim-time module overlap warning for ``open`` hives (bh-s295ru, D4: warn, never refuse).

Under an effective ``open`` write policy several frames claim beads of one hive on their own
replicas.  After a claim, and after a hive-data pull, this module maps the bead's ``path:`` and
``component:`` labels to modules through the module inventory and lists the in-progress claims
of OTHER frames that touch the same modules.  It only prints: the claim's exit code and result
never change.

The inventory is built in process (generated-artifacts ADR, Amendment 1, A1.9):
``module_inventory.build_inventory`` over the hive main clone's tracked files.  The result is
cached at ``<main>/.bh/generated/module-inventory-v1.json`` (gitignored) together with the main
clone's ``HEAD^{tree}`` and a hash of the running ``module_inventory`` rules, so an upgraded
``bh`` regroups an unchanged tree; a missing, unreadable or mismatched cache is rebuilt, and a
failed cache write is ignored.  A clone whose git does not ignore that path gets no cache write,
so the cache never dirties a main clone.  A tree that tracks nothing under ``src/beadhive/`` gets
no build: the inventory models the beadhive layout.

Label to module rules:

* ``path:<p>`` -> ``module_inventory.module_for_path(<p>, inventory)``; an unowned path (or a
  path the inventory cannot map) is *unmapped*.
* ``component:<name>`` -> the module whose id is ``<name>``, else the first existing id of
  ``modules/<name>``, ``kernel/<name>``, ``adapters/<name>``, ``integrations/<name>``,
  ``packages/<name>``, ``packages/beadhive-<name>``, ``crates/<name>``; only when none of those
  exists, ``flat/<name>`` (``-`` and ``_`` are interchangeable); a name matching none is
  *unmapped*.

A claim's frame is its ``claim-frame:<frame>`` label when pairing recorded one.  Without it
(pairing not yet written) the frame is unknown: the warning says so and names the assignee, and
the same-frame row cannot apply, so such a claim is warned about even if it is this frame's own.
A claim whose frame is this frame is the same frame and never warned.

The hive-data pull is the claim's own refresh (``work._pull_state``, run first in
``LifecycleCommands.claim``): its outcome is passed in as ``refresh_failure``; this module never
pulls a second time.  The policy gate is ``write_policy.for_dir(...).open``, so the hive's writer
frame warns as well as its replicas.

The outcome lines (each a plain stderr line, none when there is nothing to say):

* no ``path:`` / ``component:`` label -> one "no footprint" line;
* labels that map to no module -> one line naming them;
* the claim's hive-data refresh failed or timed out, or other claims cannot be read -> one
  "skipped" line with the reason; the hive has no ``src/beadhive`` layout, or the inventory
  cannot be built -> one "skipped" line;
* one warning per other bead sharing a module: bead id, frame, shared module ids.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import log

__all__ = [
    "CACHE",
    "CACHE_KEY",
    "NoInventoryLayout",
    "after_claim",
    "footprint",
    "lines",
    "load_inventory",
    "modules_for",
]

#: The in-process inventory cache under the hive's main clone (gitignored), and its key file:
#: the ``HEAD^{tree}`` it was built from, the SHA-256 of the cached bytes and that of the
#: ``module_inventory`` source that built it.
CACHE = ".bh/generated/module-inventory-v1.json"
CACHE_KEY = ".bh/generated/module-inventory-v1.key.json"
#: The layout ``module_inventory.build_inventory`` models; a tree without it gets no build.
LAYOUT = "src/beadhive/"
CLAIM_FRAME = "claim-frame:"
_LAYERS = ("modules", "kernel", "adapters", "integrations", "packages", "crates")

#: ``claims() -> in-progress claims`` (``failover_reclaim.Claim``-shaped: bead, assignee, labels).
ClaimReader = Callable[[], Sequence[Any]]


def footprint(labels: Iterable[str]) -> tuple[list[str], list[str]]:
    """``(paths, components)`` of a bead's ``path:`` and ``component:`` labels, sorted."""
    paths, components = set(), set()
    for label in labels:
        text = str(label)
        if text.startswith("path:") and text[5:]:
            paths.add(text[5:])
        elif text.startswith("component:") and text[10:]:
            components.add(text[10:])
    return sorted(paths), sorted(components)


def _component_module(name: str, ids: set[str]) -> str | None:
    spellings = [name, name.replace("-", "_"), name.replace("_", "-")]
    for spelling in spellings:
        candidates = [spelling] + [f"{layer}/{spelling}" for layer in _LAYERS]
        candidates.append(f"packages/beadhive-{spelling}")
        for candidate in candidates:
            if candidate in ids:
                return candidate
    # a flat group answers only a name that nothing else does
    return next((f"flat/{s}" for s in spellings if f"flat/{s}" in ids), None)


def modules_for(labels: Iterable[str], inventory: Mapping[str, Any]) -> tuple[set[str], list[str]]:
    """``(module ids, unmapped label names)`` for a bead's footprint labels."""
    module_inventory = importlib.import_module("beadhive.module_inventory")
    ids = {str(m["id"]) for m in inventory["modules"]}
    paths, components = footprint(labels)
    found: set[str] = set()
    unmapped: list[str] = []
    for path in paths:
        try:
            module = module_inventory.module_for_path(path, inventory)
        except ValueError:
            module = None
        if module:
            found.add(module)
        else:
            unmapped.append(f"path:{path}")
    for name in components:
        module = _component_module(name, ids)
        if module:
            found.add(module)
        else:
            unmapped.append(f"component:{name}")
    return found, unmapped


def _frame_of(claim: Any) -> str | None:
    """The claim's frame from its ``claim-frame:`` label, ``None`` when pairing has none."""
    for label in sorted(str(item) for item in claim.labels):
        if label.startswith(CLAIM_FRAME) and label[len(CLAIM_FRAME) :]:
            return label[len(CLAIM_FRAME) :]
    return None


class NoInventoryLayout(Exception):
    """The hive tracks nothing under ``src/beadhive/``, so there is no module inventory."""


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=True, timeout=60
    ).stdout


def _checked(document: Any) -> Mapping[str, Any]:
    if not isinstance(document, dict) or not isinstance(document.get("modules"), list):
        raise ValueError("no modules list")
    return document


def _rules_hash() -> str:
    """SHA-256 of the source of the module that groups paths into modules."""
    source = importlib.import_module("beadhive.module_inventory").__file__
    return hashlib.sha256(Path(str(source)).read_bytes()).hexdigest()


def _cache_key(tree: str, data: bytes) -> dict[str, str]:
    return {"tree": tree, "sha256": hashlib.sha256(data).hexdigest(), "rules": _rules_hash()}


def _read_cache(root: Path, tree: str) -> Mapping[str, Any] | None:
    """The cached inventory when its key names `tree`, the cached bytes and the running grouping
    rules; else ``None``."""
    try:
        key = json.loads((root / CACHE_KEY).read_text(encoding="utf-8"))
        data = (root / CACHE).read_bytes()
        if key != _cache_key(tree, data):
            return None
        return _checked(json.loads(data))
    except (OSError, ValueError):
        return None


def _write_atomic(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _cache_ignored(root: Path) -> bool:
    """Whether git ignores the cache and its key file in `root`: a main clone that does not is
    never written to, so the cache cannot dirty it (a dirty main clone refuses ``bh work
    merge``).  A probe that times out or cannot run counts as not ignored (A1.9: a failed cache
    write is ignored), so the overlap check itself still runs."""
    for name in (CACHE, CACHE_KEY):
        try:
            probe = subprocess.run(
                ["git", "-C", str(root), "check-ignore", "-q", name],
                capture_output=True,
                check=False,
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if probe.returncode != 0:
            return False
    return True


def _write_cache(root: Path, tree: str, text: str) -> None:
    """Best effort: a failed or skipped write only means the next claim builds again."""
    if not _cache_ignored(root):
        return
    data = text.encode("utf-8")
    try:
        key = _cache_key(tree, data)
        (root / CACHE).parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(root / CACHE, data)
        _write_atomic(root / CACHE_KEY, (json.dumps(key, sort_keys=True) + "\n").encode())
    except OSError:
        return


def load_inventory(root: Path) -> Mapping[str, Any]:
    """The module inventory of the main clone `root`, built in process and cached by its
    ``HEAD^{tree}`` (A1.9) and the grouping rules.  Raises :class:`NoInventoryLayout` for a hive
    without the beadhive layout, and any build or git error otherwise."""
    root = Path(root)
    tree = _git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    cached = _read_cache(root, tree)
    if cached is not None:
        return cached
    tracked = [path for path in _git(root, "ls-files", "-z").decode().split("\0") if path]
    if not any(path.startswith(LAYOUT) for path in tracked):
        raise NoInventoryLayout
    module_inventory = importlib.import_module("beadhive.module_inventory")
    document = module_inventory.build_inventory(root, tracked)
    _write_cache(root, tree, module_inventory.render(document))
    return document


def lines(
    *,
    bead: str,
    labels: Iterable[str],
    this_frame: str,
    root: Path,
    refresh_failure: str = "",
    claims: ClaimReader,
) -> list[str]:
    """The overlap output for claiming `bead` on an ``open`` hive (see the module doc)."""
    if refresh_failure:
        return [
            f"overlap check skipped: hive-data pull failed ({refresh_failure}); the claim proceeds"
        ]
    labels = list(labels)
    paths, components = footprint(labels)
    if not paths and not components:
        return [f"{bead}: no footprint (no path: or component: label), overlap not checked"]
    try:
        inventory = load_inventory(root)
    except NoInventoryLayout:
        return [
            "overlap check skipped: no module inventory for this hive (no src/beadhive layout); "
            "the claim proceeds"
        ]
    except Exception as exc:  # noqa: BLE001 - the overlap check never fails a claim
        return [f"overlap check skipped: module inventory unavailable ({exc}); the claim proceeds"]
    mine, unmapped = modules_for(labels, inventory)
    if not mine:
        return [
            f"{bead}: overlap not checked; labels map to no inventory module: {', '.join(unmapped)}"
        ]
    try:
        others = list(claims())
    except Exception as exc:  # noqa: BLE001 - the overlap check never fails a claim
        return [
            f"overlap check skipped: other frames' claims unreadable ({exc}); the claim proceeds"
        ]
    out = []
    for claim in sorted(others, key=lambda c: str(c.bead)):
        frame = _frame_of(claim)
        if str(claim.bead) == bead or (frame is not None and frame == this_frame):
            continue
        shared, _ = modules_for(claim.labels, inventory)
        shared &= mine
        if shared:
            who = frame if frame else f"unknown (assignee {claim.assignee or '?'})"
            out.append(
                f"⚠ overlap: {claim.bead} (frame {who}) is in progress on the same "
                f"module(s) as {bead}: {', '.join(sorted(shared))}. Not refused: expect merge "
                "conflicts there."
            )
    return out


# ---- the claim hook ------------------------------------------------------------------------


def _default_claims(main: Path) -> ClaimReader:
    def read() -> Sequence[Any]:
        node = importlib.import_module("beadhive.fence_data").node_for(Path(main))
        if node is None:
            raise RuntimeError("the hive's data is not readable here")
        return node.claims()

    return read


def _this_frame(cfg: Any, main: Path) -> str:
    """This process's frame: off the writer, the frame it is; on the writer, the writer's own."""
    write_policy = importlib.import_module("beadhive.write_policy")
    where = write_policy.off_primary(cfg=cfg, hive_dir=main)
    if where is not None:
        return str(where.this_frame or "")
    guard = importlib.import_module("beadhive.guard")
    state = guard.writer_state(cfg=cfg, hive_dir=main)
    if state is not None:
        return str(state[1] or "")
    lease = guard.primary_state("", cfg=cfg, hive_dir=main)
    return str(lease[1] or "") if lease is not None else ""


def after_claim(
    cfg: Any,
    main: Path,
    bead: str,
    labels: Iterable[str],
    *,
    refresh_failure: str = "",
    echo: Callable[[str], None] | None = None,
    claims: ClaimReader | None = None,
    is_open: bool | None = None,
    this_frame: str | None = None,
) -> list[str]:
    """Print the overlap output for a just-made claim; returns the lines printed.  Only under an
    effective ``open`` write policy (the writer's frame included): every other policy prints
    nothing.  `refresh_failure` is the claim's own refresh outcome.  Never raises."""
    try:
        if is_open is None:
            policy = importlib.import_module("beadhive.write_policy").for_dir(Path(main), cfg)
            is_open = bool(policy is not None and policy.open)
        if not is_open:
            return []
        out = lines(
            bead=bead,
            labels=labels,
            this_frame=_this_frame(cfg, Path(main)) if this_frame is None else this_frame,
            root=Path(main),
            refresh_failure=refresh_failure,
            claims=claims or _default_claims(Path(main)),
        )
    except Exception as exc:  # noqa: BLE001 - the overlap check never fails a claim
        log.get_logger(__name__).warning("overlap_check_failed", bead=bead, error=str(exc))
        return []
    emit = echo or (lambda text: print(text, file=sys.stderr))
    for line in out:
        emit(line)
    return out
