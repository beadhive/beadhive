"""The trust seam's edge: build a hive's policy from config, and the boundary read filter.

``modules.work.application.trust_policy.ConfiguredTrustPolicy`` is the seam; it reads nothing
itself.  This module is where it meets the world (trust ADR sections 5, 6 and 8):

* **Config, global layer only.**  :func:`trust_inputs` reads ``work.validation_trust`` from the
  loaded config's GLOBAL ``work`` mapping (``config.load()``: the fleet layer, with host
  overrides of the trust section already refused at load), never from a per-hive entry and
  never from the process environment: ``BeadhiveConfig``'s ``BH_WORK__…`` settings layer is not
  consulted, so ``BH_WORK__VALIDATION_TRUST`` cannot make a remote verdict count.  A per-hive
  trust value, an invalid trust or routing section, or a trust name routed with another type is
  a refusal that turns every remote entry off for that hive (fail closed).
* **The hive's own settings** (:class:`HiveTrustSettings`: integration branch, effective
  ``work.landing`` / ``work.validation``, the verdict TTL, the repository, its validation root
  and the ``bh`` home) are read by the caller (``selective_validation.hive_trust_settings``),
  so this module imports no legacy module.
* **Trusted root.**  The pinned ``trusted_root.jsonl`` is installed by the operator, content
  addressed, at ``<bh home>/validation/trusted-roots/<sha256>.jsonl``
  (:func:`trusted_root_path`).  A missing file fails every verification; a file whose digest is
  not the pin is the verifier's ``trusted-root-pin`` refusal.  Refreshing it is a config change
  (a new pin), never automatic.
* **The attested store** is the hive's ``<git-private>/validation``
  (``application.attested_store``); :func:`trust_policy_for_hive` records through it.
* **The boundary read filter** (:func:`reuse_filter`): at ``selective_validation``'s exact-tree
  reuse seam, an attested record counts for key K only at the column ``landing_boundary``
  computes from the caller's explicit ``target_ref``, only for a routed entry whose trust entry
  accepts that column and key, and only after re-verification at use.  With no ``accept``-mode
  trust entry listing that column the filter is ``None`` before any hive setting is read: the
  gate reads nothing new, today's behaviour byte for byte.
* **finish-exact** (trust ADR Amendment S1B).  Only a caller that names its finish candidate
  (``reuse_filter(..., finish=)``) can reach the column, and the filter then reads only records
  accepted at ``finish-exact`` and re-verifies them against that candidate (F1, F2).  F5's
  shared-land input is :attr:`HiveTrustSettings.shared_land`.
* **release-exact** (trust ADR Amendment RX).  Only a caller that names its release commit R
  (``reuse_filter(..., release_commit=)``, phase ``release`` onto the integration branch) can
  reach the column; the filter then reads only records accepted at ``release-exact`` and
  re-verifies them against R (R1, R2).  With ``release-exact`` not configured the filter is
  ``None`` before anything is read, as at every column.
* **Shared results** (trust ADR Amendment PE.3).  With ``share: true`` on a routed entry, a gate
  at ``submit`` or ``merge`` reads that entry's records whatever column accepted them, and may
  carry one (:meth:`AttestedReuse.lookup` with ``source``).  A red for the tree and command,
  local (``local_red``) or reported, refuses it.  Nothing is written.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..modules.config.application import validation_routing as routing_config
from ..modules.config.contracts import validation_trust_problems
from ..modules.work.application.attested_store import AttestedStore
from ..modules.work.application.trust_policy import (
    ConfiguredTrustPolicy,
    TrustMaterial,
    TrustReport,
    VerifierFactory,
    keyless_factory,
)
from ..modules.work.application.validation_routing import entry_for
from ..modules.work.contracts.trust_seam import BackendEntry, Column, FinishCandidate
from ..modules.work.domain.landing_boundary import landing_boundary

__all__ = [
    "TRUSTED_ROOTS_DIR",
    "AttestedReuse",
    "FileTrustMaterial",
    "HiveTrustSettings",
    "TrustInputs",
    "may_accept_at",
    "may_shadow_at",
    "release_exact_entries",
    "release_push_entries",
    "release_push_keys",
    "reuse_filter",
    "trust_inputs",
    "trust_policy_for_hive",
    "trusted_root_path",
]

TRUSTED_ROOTS_DIR = Path("validation") / "trusted-roots"
_SHA256 = re.compile(r"[0-9a-f]{64}")


def trusted_root_path(sha256: str, *, home: Path) -> Path | None:
    """Where the trusted root pinned by ``sha256`` is installed, or ``None`` for a bad pin."""
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        return None
    return Path(home) / TRUSTED_ROOTS_DIR / f"{sha256}.jsonl"


@dataclass(frozen=True)
class FileTrustMaterial:
    """The production ``TrustMaterial``: files on this host, trusted roots under ``home``."""

    home: Path

    def trusted_root(self, sha256: str) -> bytes | None:
        path = trusted_root_path(sha256, home=self.home)
        return self.read(path) if path is not None else None

    def read(self, path: Path) -> bytes | None:
        try:
            return Path(path).read_bytes()
        except (OSError, TypeError):
            return None


@dataclass(frozen=True)
class HiveTrustSettings:
    """What the edge needs of the hive beyond the trust and routing sections.

    ``ttl`` is the verdict TTL (the shorter of the global and the hive's ``work.ledger_ttl``);
    ``landing`` and ``validation`` the hive's effective ``work.landing`` / ``work.validation``
    (condition 13); ``repo`` the hive's repository (the validator digest is recomputed there);
    ``validation_root`` its ``<git-private>/validation`` (``None`` without one); ``home`` the
    ``bh`` home the trusted roots are installed under.  ``shared_land`` is whether a land onto
    the integration branch is a shared land (Amendment S1B, F5): ``None`` when not resolved,
    which refuses ``finish-exact`` and changes no other column.
    """

    integration_branch: str
    landing: str
    validation: str
    ttl: dt.timedelta
    repo: Path
    validation_root: Path | None
    home: Path
    shared_land: bool | None = None


def _work(document) -> Mapping:
    work = document.get("work") if isinstance(document, Mapping) else None
    return work if isinstance(work, Mapping) else {}


@dataclass(frozen=True)
class TrustInputs:
    """The trust and routing inputs of one hive's policy (module docstring)."""

    trust: dict
    routed: dict[str, BackendEntry]
    problems: tuple[str, ...]


def trust_inputs(cfg, entry) -> TrustInputs:
    """The global trust section, the hive's routed entries and every refusal, for ``entry``."""
    from pydantic import ValidationError

    global_work, hive_work = _work(cfg), _work(entry)
    problems = list(routing_config.trust_layer_problems(hive_work or None))
    try:
        trust = routing_config.global_trust(global_work)
    except ValueError:  # a pydantic ValidationError is a ValueError too
        trust = {}
        problems.append("work.validation_trust does not validate (see bh config validate)")
    problems.extend(validation_trust_problems(trust))
    try:
        routing = routing_config.effective_routing(global_work, hive_work or None)
    except ValidationError:
        routing = None
        problems.append("work.validation_routing does not validate (see bh config validate)")
    routed: dict[str, BackendEntry] = {}
    if routing is not None and routing.enabled:
        problems.extend(routing_config.trust_type_problems(routing, trust))
        routed = {backend.name: entry_for(backend) for backend in routing.enabled_backends()}
    return TrustInputs(trust=trust, routed=routed, problems=tuple(problems))


def trust_policy_for_hive(
    cfg,
    entry,
    settings: HiveTrustSettings,
    *,
    clock: Callable[[], dt.datetime] | None = None,
    material: TrustMaterial | None = None,
    verifier_factory: VerifierFactory | None = None,
    record: bool = True,
    lands_bead: bool = False,
) -> ConfiguredTrustPolicy:
    """The trust seam for ``entry``'s hive; it records into the hive's attested store when
    ``record`` and the hive has a validation root."""
    inputs = trust_inputs(cfg, entry)
    factory = verifier_factory or keyless_factory(
        repo=settings.repo, integration_branch=settings.integration_branch
    )
    recorder = (
        AttestedStore(settings.validation_root)
        if record and settings.validation_root is not None
        else None
    )
    return ConfiguredTrustPolicy(
        inputs.trust,
        routed=inputs.routed,
        landing=settings.landing,
        validation=settings.validation,
        ttl=settings.ttl,
        material=material or FileTrustMaterial(settings.home),
        verifier_factory=factory,
        problems=inputs.problems,
        recorder=recorder,
        shared_land=settings.shared_land,
        lands_one_bead=lands_bead,
        **({"clock": clock} if clock is not None else {}),
    )


@dataclass(frozen=True)
class AttestedReuse:
    """The boundary read filter for one gate: ``boundary`` is the target's column and
    ``candidate`` the gate's own finish candidate (``finish-exact`` only, F1 at use)."""

    policy: ConfiguredTrustPolicy
    store: AttestedStore
    boundary: Column
    candidate: FinishCandidate | None = None
    #: The gate's own release commit R (``release-exact`` only, R1 at use).
    release_commit: str | None = None
    #: ``(tree, cmd_hash)`` to the local red that stands there, or ``""`` (Amendment PE.1).
    #: ``None`` turns sharing off: without a way to see local reds nothing is shared.
    local_red: Callable[[str, str], str] | None = None

    @property
    def sharing(self) -> bool:
        """Whether some routed entry shares at this gate's column (Amendment PE.3)."""
        return self.local_red is not None and any(
            self.policy.shares(entry, self.boundary) for entry in self.policy.routed.values()
        )

    def red(self, key: str, cmd_hash: str, tree: str) -> str:
        """Why a red bars every shared result of ``key`` at ``tree``, or ``""``."""
        if self.local_red is None:
            return "local reds cannot be read"
        if found := self.local_red(tree, cmd_hash):
            return found
        return self.store.red_reported(tree, cmd_hash, key)

    def recent_trees(self, cmd_hash: str, *, exclude: Iterable[str], limit: int) -> list[str]:
        """At most ``limit`` of the newest attested trees of ``cmd_hash`` not in ``exclude``:
        the places a shared carry may look (Amendment PE.2)."""
        skipped = set(exclude)
        trees = [t for t in self.store.attested_trees(cmd_hash) if t not in skipped]
        return trees[: max(limit, 0)]

    def lookup(
        self,
        key: str,
        cmd_hash: str,
        tree: str,
        *,
        source: bool = False,
        why: list[str] | None = None,
    ) -> TrustReport | None:
        """An accepted re-verification of a stored attested record of ``key`` at ``tree`` and
        ``cmd_hash`` (the local catalog's), at this gate's column; ``None`` when none counts.
        Records on the other side of ``finish-exact`` are never read (F2), except by an entry
        that shares at this column (Amendment PE.3).  A ``source`` of a carry is read from a
        sharing entry only.  ``why``, under sharing only, receives what refused a record."""
        sharing = self.sharing
        side = None if sharing else self.boundary
        refusals: list[str] = []
        read = False
        for found in self.store.find(tree, cmd_hash, key, boundary=side):
            read = True
            entry = self.policy.routed.get(found.entry_name)
            if entry is None or found.record["entry"].get("type") != entry.type:
                continue
            shared = sharing and self.policy.shares(entry, self.boundary)
            if source and not shared:
                continue
            if not self.policy.counts(entry, key, self.boundary):
                continue
            if shared and (red := self.red(key, cmd_hash, tree)):
                refusals.append(red)
                continue
            report = self.policy.reverify(
                entry,
                key,
                self.boundary,
                tree,
                cmd_hash,
                binding=found.binding,
                material=found.material,
                digests=found.digests,
                recorded_boundary=found.boundary,
                ledger=found.ledger,
                candidate=self.candidate,
                release_commit=self.release_commit,
            )
            if report.accepted:
                return report
            refusals.append(report.reason)
        if sharing and why is not None:
            if not read and self.store.holds_record(tree, cmd_hash):
                refusals.append("a stored record is incomplete or unreadable")
            why.extend(dict.fromkeys(refusals))
        return None


def may_accept_at(cfg, boundary: str | None) -> bool:
    """Cheap pre-check: does any global trust entry name ``mode: accept`` at ``boundary``?

    ``boundary=None`` asks for any column at all: the gate's first question, before it reads
    anything else (the integration branch included) to work out its own column."""
    section = _work(cfg).get(routing_config.TRUST_KEY)
    if not isinstance(section, Mapping):
        return False
    return any(
        isinstance(rule, Mapping)
        and rule.get("mode") == "accept"
        and isinstance(rule.get("accept_at"), list)
        and (boundary in rule["accept_at"] if boundary is not None else bool(rule["accept_at"]))
        for rule in section.values()
    )


def may_shadow_at(cfg, boundary: str | None) -> bool:
    """Cheap pre-check: does any global trust entry (``mode: shadow`` or ``accept``) list
    ``boundary`` in ``shadow_at``?  ``boundary=None`` asks for any column at all.  Absent
    ``shadow_at`` everywhere (the default) is ``False``."""
    section = _work(cfg).get(routing_config.TRUST_KEY)
    if not isinstance(section, Mapping):
        return False
    return any(
        isinstance(rule, Mapping)
        and rule.get("mode") in ("shadow", "accept")
        and isinstance(rule.get("shadow_at"), list)
        and (boundary in rule["shadow_at"] if boundary is not None else bool(rule["shadow_at"]))
        for rule in section.values()
    )


#: The column of the release preflight's read (trust ADR Amendment RX, RX.1).
_RELEASE_EXACT = "release-exact"
#: The only remote row with a ``release-exact`` cell (Amendment RX, RX.1).
_RELEASE_EXACT_ROW = ("gh-actions", "main-with-input")


def release_exact_entries(cfg, entry, *, accept: bool) -> tuple[str, ...]:
    """The routed ``gh-actions`` ``main-with-input`` entries whose trust rule lists
    ``release-exact`` (trust ADR Amendment RX), by name.

    With ``accept`` only the entries in ``mode: accept`` that list it in ``accept_at`` (the
    configuration RX.5's bump-tree rule keys on); without it every entry that lists it in
    ``shadow_at`` or ``accept_at`` under ``mode: shadow`` or ``accept`` (what ``--remote`` may
    dispatch for, RX.3 step 1).  A config read and nothing else: no attestation, route ledger
    entry or store is read.  A refused trust or routing configuration answers ``()``, and so
    does a configuration that names ``release-exact`` nowhere, before anything is validated."""
    section = _work(cfg).get(routing_config.TRUST_KEY)
    if not isinstance(section, Mapping) or not any(
        isinstance(rule, Mapping)
        and any(
            isinstance(rule.get(field), list) and _RELEASE_EXACT in rule[field]
            for field in ("accept_at", "shadow_at")
        )
        for rule in section.values()
    ):
        return ()
    inputs = trust_inputs(cfg, entry)
    if inputs.problems:
        return ()
    found: list[str] = []
    for name, backend in sorted(inputs.routed.items()):
        rule = inputs.trust.get(name)
        if rule is None or (backend.type, backend.dispatch_shape) != _RELEASE_EXACT_ROW:
            continue
        if accept:
            listed = rule.mode == "accept" and _RELEASE_EXACT in rule.accept_at
        else:
            listed = rule.mode in ("shadow", "accept") and (
                _RELEASE_EXACT in rule.accept_at or _RELEASE_EXACT in rule.shadow_at
            )
        if listed:
            found.append(name)
    return tuple(found)


def release_push_entries(cfg, entry) -> tuple[str, ...]:
    """The entries step 2 of Amendment RX (RX.6) lets the release push read, by name: every
    routed entry accepting ``release-exact`` (:func:`release_exact_entries` with ``accept``),
    and only when **each** of them sets its own ``release_push`` switch.  An entry accepting
    ``release-exact`` without the switch could otherwise count at the release push through the
    shared column, so one such entry answers ``()`` for the hive.  A config read and nothing
    else; a configuration that sets ``release_push`` nowhere (the default) answers ``()``
    before anything is validated, and so does a refused one."""
    section = _work(cfg).get(routing_config.TRUST_KEY)
    if not isinstance(section, Mapping) or not any(
        isinstance(rule, Mapping) and rule.get("release_push") is True for rule in section.values()
    ):
        return ()
    accepted = release_exact_entries(cfg, entry, accept=True)
    if not accepted:
        return ()
    trust = trust_inputs(cfg, entry).trust
    if not all(getattr(trust.get(name), "release_push", False) is True for name in accepted):
        return ()
    return accepted


def release_push_wait_seconds(cfg, entry) -> int | None:
    """The longest B's ``release-exact`` gate run can keep one entry step 2 reads
    (:func:`release_push_entries`) waiting, in seconds (bh-8bqi9a): its ``queue_timeout``
    (counted from the dispatch) plus its ``timeout`` (counted from the run's start), the largest
    over those entries.  ``None`` when step 2 reads no entry, the routing section does not
    validate or none of them carries both bounds.  A config read and nothing else."""
    entries = release_push_entries(cfg, entry)
    if not entries:
        return None
    try:
        routing = routing_config.effective_routing(_work(cfg), _work(entry) or None)
    except ValueError:  # a pydantic ValidationError is a ValueError too
        return None
    backends = {backend.name: backend for backend in routing.enabled_backends()}
    bounds = [
        queue + run
        for name in entries
        if isinstance(queue := getattr(backends.get(name), "queue_timeout_seconds", None), int)
        and isinstance(run := getattr(backends.get(name), "timeout_seconds", None), int)
    ]
    return max(bounds) if bounds else None


def release_push_keys(cfg, entry, keys: Iterable[str]) -> frozenset[str] | None:
    """Of ``keys``, those B's ``release-exact`` run may prove for the release push (RX.6): an
    entry step 2 reads (:func:`release_push_entries`) whose routing entry's ``accepts`` admits
    the key and whose trust rule lists it in ``accept_keys``.  Every other key can only ever be
    proven locally, so the release push may run it without waiting for B's run.

    ``None`` when step 2 reads no entry or the configuration is refused or unreadable: the
    caller then cannot tell the two apart and keeps today's order.  A config read and nothing
    else: no attestation, route ledger entry or store is read."""
    entries = release_push_entries(cfg, entry)
    if not entries:
        return None
    inputs = trust_inputs(cfg, entry)
    if inputs.problems:
        return None
    try:
        routing = routing_config.effective_routing(_work(cfg), _work(entry) or None)
    except ValueError:  # a pydantic ValidationError is a ValueError too
        return None
    if not routing.enabled:
        return None
    backends = {backend.name: backend for backend in routing.enabled_backends()}
    wanted = tuple(keys)
    found: set[str] = set()
    for name in entries:
        backend, rule = backends.get(name), inputs.trust.get(name)
        if backend is None or rule is None:
            continue
        found.update(
            key for key in wanted if backend.accepts.admits(key) and key in rule.accept_keys
        )
    return frozenset(found)


def reuse_filter(
    cfg,
    entry,
    *,
    phase: str | None,
    target_ref: str | None,
    integration_branch: str,
    settings: Callable[[], HiveTrustSettings],
    clock: Callable[[], dt.datetime] | None = None,
    material: TrustMaterial | None = None,
    verifier_factory: VerifierFactory | None = None,
    finish: FinishCandidate | None = None,
    release_commit: str | None = None,
    local_red: Callable[[str, str], str] | None = None,
    lands_bead: bool = False,
) -> AttestedReuse | None:
    """The boundary read filter for a gate under ``phase`` onto ``target_ref``, or ``None``.

    ``None`` -- read nothing -- unless some global trust entry is in ``accept`` mode at the
    column ``landing_boundary(phase, target_ref, integration_branch)`` gives; only then is
    ``settings()`` read.  Also ``None`` when the hive has no validation root or its policy has a
    trust problem.  ``finish`` is the caller's finish candidate: its M is ``landing_boundary``'s
    ``candidate`` (row 1a or 1b), and the filter re-verifies against it (Amendment S1B).
    ``release_commit`` is the release preflight's R (Amendment RX): with ``phase`` ``release`` onto
    the integration branch it is ``landing_boundary``'s ``candidate`` (row 1c), the filter reads
    only ``release-exact`` records (R2) and re-verifies them against R (R1).  A caller passing
    both ``finish`` and ``release_commit`` is refused: a gate has one candidate.
    ``local_red`` is the caller's reader of local reds, required for sharing (Amendment PE).
    ``lands_bead`` says the gate is the merge of one bead (PE.4): without it nothing is read at
    ``finish``, whatever ``accept_at`` lists."""
    if not isinstance(phase, str) or not isinstance(cfg, Mapping):
        return None
    if finish is not None and release_commit is not None:
        return None
    boundary = landing_boundary(
        phase,
        target_ref,
        integration_branch,
        candidate=finish.merge if finish is not None else release_commit,
    )
    if not may_accept_at(cfg, boundary) or (boundary == "finish" and not lands_bead):
        return None
    hive = settings()
    if hive.validation_root is None:
        return None
    policy = trust_policy_for_hive(
        cfg,
        entry,
        hive,
        clock=clock,
        material=material,
        verifier_factory=verifier_factory,
        record=False,
        lands_bead=lands_bead,
    )
    if policy.problems:
        return None
    return AttestedReuse(
        policy=policy,
        store=AttestedStore(hive.validation_root),
        boundary=boundary,
        candidate=finish if boundary == "finish-exact" else None,
        release_commit=release_commit if boundary == "release-exact" else None,
        local_red=local_red,
    )
