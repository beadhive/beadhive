"""Canonical typed contracts for Beadhive configuration.

Single source of truth for keys, types, defaults, enums and field descriptions. This is a
VALIDATION + SCHEMA layer only: it does NOT replace :mod:`beadhive.config`'s ~40 getters or
its ruamel round-trip read/write path (comments + flow-style ``managed_repos`` entries must
survive edits, which a plain pydantic model can't preserve) — those keep working unchanged.
``BeadhiveConfig`` exists so a loaded config can be *checked* against it (bh-5cgm.2's
``validate_config()``), and so the shape is discoverable (bh-5cgm.4's ``bh config schema``).

Versioning (docs/design/config-schema-versioning.md, when it lands — see epic bh-5cgm for the
interim design write-up): ``schema_version`` is a single monotonic integer; ``SCHEMA_VERSION``
is the current one, stamped into fresh configs by the template + ``bh config init``. A version
bump is reserved for a genuinely breaking change (rename/removal/type change needing a
transform); an additive field with a sane default does NOT bump it — so every field here is
optional with a default, and every non-trivial section is a nested sub-model, to keep bumps
rare. ``env_nested_delimiter="__"`` makes any field overridable as ``BH_SECTION__KEY`` (or
``BH_SECTION__SUBSECTION__KEY``); ``nested_model_default_partial_update=True`` means a partial
override (e.g. only ``BH_WORK__MAX_COMMITS``) merges onto the section's defaults instead of
re-deriving the whole sub-model from env alone and wiping its sibling fields.
``extra="forbid"`` at every level (top-level and nested) catches an unknown/stale/typo'd key
instead of silently ignoring it.
"""

from __future__ import annotations

import datetime
import difflib
import json
import os
import re
import types
import typing
from collections.abc import Collection, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StrictBool,
    TypeAdapter,
    ValidationError,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_core import PydanticCustomError, PydanticUndefined
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from ...complexity import ComplexityTier, tier_names
from ...kernel.daemon.contracts.config import HostDaemonConfig
from ..tracker.contracts import MAX_REQUEST_TIMEOUT_SECONDS
from .domain.runtime_names import check_runtime_name_syntax

#: ISO-8601 duration parser for `WorkConfig.ledger_ttl` — pydantic's own, so `P1D` / `PT30M`
#: need no hand-rolled grammar (`config.duration_seconds` uses the same adapter at read time).
_TIMEDELTA = TypeAdapter(datetime.timedelta)
_HTTP_ENDPOINT = TypeAdapter(AnyHttpUrl)

#: The one placeholder `WorkConfig.validate_subset` must carry, defined here because this module
#: imports nothing of bh's: `converge.PLACEHOLDER` and `config._validate`'s write-path check are
#: both this constant, so the rule cannot drift between the schema, the setter, and the reader.
SUBSET_PLACEHOLDER = "{tests}"

# First official schema version. Bump only for a breaking change (rename/removal/type change
# that needs a transform) — see the module docstring.
SCHEMA_VERSION = 1

# ``beads`` predates the typed model. The canonical compatibility model below
# validates its live engine selector while preserving opaque historical sibling
# keys; the inventory name remains explicit for compatibility callers.
CONFIG_SECTION_COMPATIBILITY_ALIASES = frozenset({"beads"})

# Canonical worktree-safety taxonomy.  The scanner re-exports these names for compatibility,
# while typed configuration and the generated schema own their defaults here.
DEFAULT_PRECIOUS_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.db",
    "*.sqlite*",
    "*.duckdb",
    "dumps/**",
    "data/**",
    "*.dump",
    "*.sql",
    "downloads/**",
    "outputs/**",
    "*.pem",
    "*.key",
)
BD_BACKUP_STORE_GLOBS: tuple[str, ...] = (".beads/backup/**", ".beads/backup.*/**")
DEFAULT_JUNK_GLOBS: tuple[str, ...] = (
    *BD_BACKUP_STORE_GLOBS,
    "node_modules/**",
    ".venv/**",
    "__pycache__/**",
    "*.pyc",
    ".pytest_cache/**",
    ".ruff_cache/**",
    "dist/**",
    "build/**",
    ".mypy_cache/**",
)
DEFAULT_PRECIOUS_MIN_BYTES = 1024 * 1024
# File names that hold a worktree wherever they are among its ignored files, matched without
# regard to case.
_DATABASE_NAMES = ("*.db", "*.db3", "*.sqlite", "*.sqlite3", "*.sqlitedb", "*.duckdb")
DEFAULT_PRECIOUS_NAMES: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    ".envrc",
    ".dev.vars",
    "*.pem",
    "*.key",
    "*.p8",
    "*.p12",
    "*.pfx",
    "*.ppk",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "*.age",
    "*.gpg",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ecdsa_sk",
    "id_ed25519",
    "id_ed25519_sk",
    ".netrc",
    ".pgpass",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "service-account.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secrets.toml",
    "*.tfstate",
    "*.tfstate.backup",
    "*.tfvars",
    *(f"{name}{end}" for name in _DATABASE_NAMES for end in ("", "-wal", "-journal")),
    "*.duckdb.wal",
)


class _Section(BaseModel):
    """Base for every nested config section: forbid unknown keys, same as the top level."""

    model_config = ConfigDict(extra="forbid")


# ---- worktrees ---------------------------------------------------------------


class WorktreeInitRule(_Section):
    """One declarative post-create worktree rule (``worktrees.init`` / a hive's
    ``worktree_init``)."""

    run: str = Field(..., description="Shell command to run in the new worktree.")
    if_exists: str | None = Field(
        None, description="Glob in the new worktree; rule only runs when it matches."
    )
    verify: bool = Field(
        False,
        description="Also run this rule in the throwaway verify checkout before validate_cmd.",
    )


_DEFAULT_WORKTREE_INIT = [
    # `*mise.toml`, not `.mise.toml`: mise accepts BOTH spellings and its own docs now favour the
    # undotted one, so the dotted-only predicate never matched a modern repo and `mise trust` never
    # ran there. Every recipe routed through `mise exec` then died on "not trusted" inside the
    # ephemeral verify checkout, and `bh work submit` reported that as a validation failure — so it
    # read as a broken change rather than an unprovisioned machine. Five agents diagnosed it
    # independently and escalated rather than editing global config: correct restraint, five
    # escalations, one glob (bh-ggfr).
    #
    # pathlib's `*` DOES match a leading dot (shell globbing does not), so one pattern covers both
    # spellings, and `any()` means the rule still fires exactly once when a repo carries both. It
    # would also match a stray `custommise.toml` — accepted over a second rule, which would run
    # `mise trust` twice. mise's NESTED locations (`mise/config.toml`, `.config/mise.toml`) stay
    # uncovered: one glob per rule, and they were not the reported failure.
    WorktreeInitRule(if_exists="*mise.toml", run="mise trust", verify=True),
    WorktreeInitRule(if_exists="pyproject.toml", run="uv sync", verify=True),
    WorktreeInitRule(
        if_exists="justfile",
        run=(
            "sh -c 'if just --show setup >/dev/null 2>&1; then just setup; "
            'else echo "just setup: not configured in this repo"; fi\''
        ),
    ),
]


class WorktreesConfig(_Section):
    """Managed worktrees — a shadow tree outside $GIT_WORKSPACE mirroring
    <group>/<org>/<repo>."""

    ephemeral: bool = Field(
        True,
        description=(
            "True (default): worktrees live in an OS temp dir, session-scoped + disposable, "
            "no sandbox grant needed (falls back to the disk root when the temp dir is tmpfs, "
            "unless allow_tmpfs is set). False: persistent worktrees under `path`."
        ),
    )
    allow_tmpfs: bool = Field(
        False,
        description=(
            "Opt in to a RAM-backed (tmpfs/ramfs) worktree root, including verify-* clean "
            "checkouts. Off by default: provisioning on tmpfs is refused and the default root "
            "is disk-backed, because per-tree venvs/caches would consume unreclaimable RAM. "
            "Env: BH_WORKTREES_ALLOW_TMPFS=1."
        ),
    )
    macos_use_temp: bool = Field(
        False,
        description=(
            "macOS only. Off by default: the ephemeral default root is NOT under $TMPDIR, "
            "because macOS periodic cleanup purges old files there and has gutted long-lived "
            "worktrees. True opts back into <os-temp>/bh-worktrees."
        ),
    )
    macos_root: str = Field(
        "",
        description=(
            "macOS only. Default worktree root when ephemeral and not using $TMPDIR. Empty "
            "(default) uses the disk root: `path` or ~/.beadhive/worktrees."
        ),
    )
    max_live: int = Field(
        64,
        ge=0,
        description=(
            "Per-host ceiling on live worktrees (bead trees and verify-* checkouts). Provisioning "
            "a new one at the cap first reclaims clean, merged trees, then refuses with a message "
            "if it is still full. 0 disables the cap. Env: BH_WORKTREES_MAX_LIVE."
        ),
    )
    ram_warn_gib: float = Field(
        4.0,
        ge=0,
        description=(
            "`bh doctor` warns that a host with no swap (SwapTotal=0) is holding more than this "
            "many GiB in RAM-backed storage (tmpfs/ramfs: worktrees, validation checkouts, "
            "TMPDIR, bh state). It also flags a tmpfs worktree root that is not opted in via "
            "allow_tmpfs and bh state dirs on RAM. 0 turns these doctor warnings off."
        ),
    )
    reclaim_on_merge: bool = Field(
        True,
        description=(
            "Remove a bead's worktree after a clean `work merge` / `work finish` (the branch "
            "stays as the durable artifact). A worktree with uncommitted changes is always kept. "
            "`work merge --rm` forces it for one call; set false to keep trees."
        ),
    )
    path: str | None = Field(
        None, description="Persistent worktree root (ephemeral=false only); $BH_WORKTREES wins."
    )
    manager: Literal["native"] = Field(
        "native",
        description=(
            "The one worktree manager that creates/attaches/removes this fleet's worktrees. "
            "native (git) is the default and only value; anything else is refused."
        ),
    )
    bead_branch: str = Field(
        "bead/{kind}/{id}",
        description="Branch suffix template for a bead worktree ({kind}=epic|issue, {id}=bead id).",
    )
    session_branch: str = Field(
        "session/{ts}-{rand}", description="Branch suffix template for an ad-hoc session worktree."
    )
    rmdir_empty: bool = Field(
        True, description="On rm/prune, remove now-empty triplet dirs up to (never including) root."
    )
    init: list[WorktreeInitRule] = Field(
        default_factory=lambda: list(_DEFAULT_WORKTREE_INIT),
        description="Global post-create provisioning rules, run before a hive's worktree_init.",
    )
    toolchain: str | list[str] | None = Field(
        None, description="Declared toolchain name(s) this repo uses (knowledge-only; bh-d0kb)."
    )
    toolchains: dict[str, dict[str, str]] | None = Field(
        None,
        description="Per-name toolchain registry overrides (replaces, not merges, a template).",
    )


# ---- work (integration-plane driver) -----------------------------------------


class DispatchConfig(_Section):
    """How the dispatcher dispatches ready beads (``work.dispatch``)."""

    mode: Literal["fanout", "collapsed", "auto"] = Field(
        "fanout",
        description="fanout (one dev/bead) | collapsed (batch beads) | auto (choose by budget).",
    )
    max_depth: Literal[0, 1, 2] = Field(
        2, description="Max nesting depth for sub-agent dispatch: 0 (none) | 1 | 2."
    )
    max_beads_per_session: int = Field(
        8, description="Max beads a collapsed session may hold before fanning out."
    )
    auto_budget: int = Field(
        8, description="Work budget (m-sized-beads) an auto-mode session may absorb."
    )
    review_mode: Literal["self", "fresh", "paired"] = Field(
        "self",
        description=(
            "Who reviews a dispatched bead: self (developer self-reviews) | fresh "
            "(separate reviewer) | paired (not yet wired; falls back to fresh)."
        ),
    )
    max_action_retries: int = Field(
        2,
        description=(
            "Loop-breaker: escalate once a bead's own event record already shows N identical "
            "failed attempts of the same action (count DERIVED from event beads, never stored)."
        ),
    )
    reviewer_cross_seat: Literal["advise", "hard"] = Field(
        "hard",
        description=(
            "Self-approval policy: hard (default, bh-e5kv — block self-approval of a "
            "type:human review gate) | advise (warn, allow — explicit opt-out)."
        ),
    )
    loop: Literal["bh", "gc"] = Field(
        "bh",
        description=(
            "Who owns the dispatcher loop: bh (default) | gc (Gas City). Under gc, bh does not "
            "run dispatch passes, take the dispatcher lease, install/start the dispatch "
            "service or reclaim gc-held claims, and `bh host dispatch status` reports "
            "`delegated`. Lifecycle verbs (claim, submit, review, merge, gate resolve) are "
            "unchanged. See docs/design/gas-city-runtime-seam-adr.md (Decision 7)."
        ),
    )
    # ---- local runtime tier (bh-c6dk.5) ----
    # In-process caps and timings for `bh work loop`. Deliberately under the EXISTING
    # work.dispatch section rather than a parallel one (bh-c6dk.5's design field), and
    # deliberately in-process only: all of these describe THIS loop process's own children, so
    # they reset on restart by design (loop-ownership-and-execution-memory-adr.md Decision 2).
    poll_interval: float = Field(
        5.0,
        description=(
            "Seconds the local runtime sleeps between poll passes. Gate latency is bounded by "
            "this (work-runtime-tiers-adr.md Limitation 1); a push doorbell is out of scope."
        ),
    )
    max_concurrency: int = Field(
        2,
        description=(
            "Max seat processes the local runtime keeps in flight at once. In-process cap, "
            "reset on restart by design; never persisted. This is the ONLY concurrency cap "
            "(`max_seats_in_flight` and its `dispatch_caps` decision core were a second, "
            "never-called implementation with the opposite zero-sentinel and are gone): values "
            "below 1 CLAMP TO 1, so there is no way to spell 'unlimited' and no way to "
            "accidentally spell 'never dispatch anything'."
        ),
    )
    max_run_seconds: float = Field(
        1800.0,
        description=(
            "Per-run wall-time cap: a seat still running after this is cancelled through the "
            "CANCEL ladder (docs/design/work-runtime-tiers-adr.md Amendment 2 §5). In-process, "
            "reset on restart. 0 disables the cap — the one place a 0 sentinel is used, and it "
            "means unlimited."
        ),
    )
    terminate_grace: float = Field(
        5.0,
        description=(
            "Seconds between the reaper's group SIGTERM and its SIGKILL. The loop polls until "
            "the group is actually gone rather than assuming either signal worked."
        ),
    )
    envelope_grace: float = Field(
        3.0,
        description=(
            "Seconds the loop holds the child's stdout pipe after signalling it, waiting for "
            "the priced envelope BEFORE reaping the group (measured at ~0.63s, bh-a7so.7 §4)."
        ),
    )
    seat_command: str = Field(
        "",
        description=(
            "Command template the local runtime spawns for a seat, e.g. 'bh-{role}'. Empty "
            "(default) resolves to 'bh-{role}' on PATH. Shell-split, {role} substituted."
        ),
    )
    seat_bundle: str = Field(
        "",
        description=(
            "Seat bundle passed to every spawned seat as '--bundle <path>' — the seat's "
            "permission mode and tool roster. Empty (default) resolves to the bundle shipped "
            "with bh. '-' passes no bundle, leaving the seat default-closed (permission mode "
            "'plan', every Bash call refused), which no write seat can complete an action "
            "under. A '--bundle' already present in seat_command wins over this. Not passed "
            "when 'bh work loop --seat-binary' substitutes a different binary."
        ),
    )


class BeadsConfig(_Section):
    """How the migrated work/planning cohorts reach Beads (``work.beads``, bh-m36pc)."""

    route: Literal["api", "api+cli-fallback", "cli"] = Field(
        "api",
        description=(
            "Which Beads route the migrated cohorts (assign / claim / resume / abandon / submit "
            "state, plan file, ready / schedule / claim-next, dispatch reads) may take. api "
            "(default): the supervised Beads service only; when no capable session can be "
            "opened the command fails closed, naming `bh host beads start --hive <hive>`. "
            "api+cli-fallback: the API when a capable session opens, else the bd CLI route "
            "selected before the first Beads operation (never a retry). cli: always the bd CLI "
            "route. An unknown value is refused, never defaulted."
        ),
    )
    explicit_routing: bool = Field(
        False,
        description=(
            "Declare bd's own routing on the hive (bh-5lpl9.1): onboard sets `routing.mode: "
            "explicit` and `routing.default: .` in .beads/config.yaml when absent, and "
            "`bh doctor` lists hives where either is unset or differs. Off by default."
        ),
    )


#: A regenerate entry's name, named in warnings and trailers (generated-artifacts ADR A1.3).
_REGENERATE_NAME = re.compile(r"[a-z0-9-]+")
#: The placeholders only a ``resolver``'s ``run`` may use: the tier writes the three index stages
#: to temporary files and substitutes them, and the resolver writes its result to ``{ours}``.
REGENERATE_PLACEHOLDERS: tuple[str, ...] = ("{base}", "{ours}", "{theirs}", "{path}")
REGENERATE_DEFAULT_TIMEOUT = 300
REGENERATE_MAX_TIMEOUT = 1800


def _tree_relative(field: str, value: str) -> str:
    """A repo-relative path or glob: non-blank, not absolute and no ``..`` component."""
    if not value.strip():
        raise ValueError(f"{field} entries must not be blank")
    if value.startswith(("/", "\\")) or re.match(r"[A-Za-z]:[\\/]", value):
        raise ValueError(f"{field} entries must be repo-relative, not absolute: {value!r}")
    if ".." in re.split(r"[\\/]", value):
        raise ValueError(f"{field} entries must not contain '..': {value!r}")
    return value


class RegenerateEntry(_Section):
    """One regenerate-tier entry (``hives.<id>.work.conflict.regenerate[]``, generated-artifacts
    ADR Amendment 1, A1.3). Per hive only: a global entry is ignored (A1.7).

    A ``generator`` rewrites whole files from the merged tree and runs with no arguments, so it
    can also regenerate a file that merged cleanly but is stale. A ``resolver`` merges one
    conflicted file from its three index stages, once per conflicted path its globs match."""

    name: str = Field(
        ...,
        description=(
            "Unique in the list, [a-z0-9-]+. Named in the tier's warnings and bubble trailers."
        ),
    )
    kind: Literal["generator", "resolver"] = Field(
        ...,
        description=(
            "generator: rewrites whole files from the merged tree, run with no arguments. "
            "resolver: merges one conflicted path from its base/ours/theirs stages."
        ),
    )
    paths: list[str] = Field(
        ...,
        description=(
            "Non-empty fnmatch globs, repo-relative, naming the files this entry owns. A glob "
            "that matches the whole tree (`*`, `**`), is absolute or contains `..` is refused."
        ),
    )
    run: list[str] = Field(
        ...,
        description=(
            "argv list (never a shell string) that rewrites the paths. Only a resolver's run may "
            "use {base}, {ours}, {theirs} and {path}; it writes its result to {ours}."
        ),
    )
    check: list[str] = Field(
        ...,
        description=(
            "argv list that exits 0 only when the paths are current. Required: an entry with no "
            "check cannot fail closed."
        ),
    )
    timeout: int = Field(
        REGENERATE_DEFAULT_TIMEOUT,
        ge=1,
        le=REGENERATE_MAX_TIMEOUT,
        description="Seconds per command (run and check each), 1-1800.",
    )
    pythonpath: list[str] = Field(
        default_factory=list,
        description=(
            "Tree-relative directories prepended to PYTHONPATH for the commands, e.g. [src]."
        ),
    )

    @field_validator("name")
    @classmethod
    def _slug_name(cls, v: str) -> str:
        if not _REGENERATE_NAME.fullmatch(v):
            raise ValueError(f"regenerate entry name must match [a-z0-9-]+: {v!r}")
        return v

    @field_validator("paths")
    @classmethod
    def _bounded_globs(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("regenerate entry paths must not be empty")
        for glob in v:
            _tree_relative("regenerate entry paths", glob)
            if not glob.replace("*", "").replace("/", ""):
                raise ValueError(f"regenerate entry paths must not match the whole tree: {glob!r}")
        return v

    @field_validator("run", "check")
    @classmethod
    def _argv(cls, v: list[str], info) -> list[str]:
        if not v or not v[0].strip():
            raise ValueError(
                f"regenerate entry {info.field_name} must be a non-empty argv list whose first "
                "element names the program"
            )
        return v

    @field_validator("pythonpath")
    @classmethod
    def _relative_pythonpath(cls, v: list[str]) -> list[str]:
        for item in v:
            _tree_relative("regenerate entry pythonpath", item)
        return v

    @model_validator(mode="after")
    def _placeholders_only_in_a_resolver_run(self) -> RegenerateEntry:
        commands = [("check", self.check)]
        if self.kind == "generator":
            commands.insert(0, ("run", self.run))
        for field, argv in commands:
            used = sorted({p for p in REGENERATE_PLACEHOLDERS for arg in argv if p in arg})
            if used:
                raise ValueError(
                    f"regenerate entry {self.name!r}: only a resolver's run may use "
                    f"{', '.join(REGENERATE_PLACEHOLDERS)}; its {field} uses {', '.join(used)}"
                )
        return self


class ConflictConfig(_Section):
    """Merge-conflict resolution policy (``work.conflict``)."""

    union_globs: list[str] = Field(
        default_factory=list,
        description="Globs naming append-only files eligible for union conflict resolution.",
    )
    regenerate: list[RegenerateEntry] = Field(
        default_factory=list,
        description=(
            "PER HIVE ONLY (hives.<id>.work.conflict.regenerate): the opt-in regenerate tier of a "
            "container refresh, generators and resolvers for generated files (generated-artifacts "
            "ADR A1.3). A global value is ignored and `bh config validate` warns. Set it only "
            "after every reader runs the release that ships the key. Default [] is today's "
            "refresh."
        ),
    )

    @field_validator("regenerate")
    @classmethod
    def _unique_names(cls, v: list[RegenerateEntry]) -> list[RegenerateEntry]:
        names = [entry.name for entry in v]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(f"regenerate entry names must be unique: {repeated}")
        return v


class DevIdentity(_Section):
    """One ``dev/<name>`` seat's identity overrides (``work.identity.devs[dev/<name>]``)."""

    name: str | None = Field(None, description="git user.name override for this seat.")
    email: str | None = Field(None, description="Author email override for this seat.")
    signing_key: str | None = Field(None, description="SSH signing key override for this seat.")
    sign: bool = Field(False, description="commit.gpgsign override for this seat.")


class IdentityConfig(_Section):
    """Agent identity stamped into each worktree at claim/assign (``work.identity``)."""

    mode: Literal["agent", "supervised"] | None = Field(
        None,
        description=(
            "agent (stamp name/email/signing_key below) | supervised (inherit the human's "
            "existing git config unchanged). Defaults to agent when any field is set, else "
            "supervised."
        ),
    )
    name: str | None = Field(None, description="git user.name + bd --actor.")
    email: str | None = Field(None, description="Stable author email (attribution).")
    signing_key: str | None = Field(None, description="SSH signing key (path or literal).")
    sign: bool = Field(False, description="commit.gpgsign.")
    devs: dict[str, DevIdentity] = Field(
        default_factory=dict,
        description="Per-developer identity overrides keyed by dev/<name>, layered over the base.",
    )
    crews: dict[str, DevIdentity] = Field(
        default_factory=dict,
        description="Deprecated alias of `devs` (devs wins on collision).",
    )
    authority: Literal["local"] = Field(
        "local",
        description=(
            "Named ClaimAuthority `bh work claim`/`submit` use to mint + resolve the acting seat "
            "(claim_authority.py). `local` (default, only tier shipped today) is LOCAL-TRUST "
            "ONLY — no spoof resistance; see the module docstring for the anti-spoof tiers "
            "tracked in spike bh-zspz."
        ),
    )


_MODEL_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._:@+-]*$")
_ENDPOINT_PROFILE = re.compile(r"^(?:profile:)?[A-Za-z][A-Za-z0-9._-]*$")


class RoutingTierConfig(_Section):
    """One model route and the inclusive complexity interval it can serve.

    The model identifier deliberately validates syntax, not a provider catalogue: providers and
    model releases change independently of Beadhive. Endpoint authentication and TLS policy do
    not belong in this entry; ``endpoint`` only selects an HTTP(S) gateway or a named profile.
    """

    model: str = Field(
        ...,
        description=(
            "Model identifier in provider/model-name form; provider and model names are not "
            "catalogue-validated."
        ),
    )
    floor: ComplexityTier = Field(
        ComplexityTier.SIMPLE,
        description="Lowest complexity tier served (inclusive); omitted means SIMPLE.",
    )
    ceiling: ComplexityTier = Field(
        ComplexityTier.REASONING,
        description="Highest complexity tier served (inclusive); omitted means REASONING.",
    )
    endpoint: str | None = Field(
        None,
        description=(
            "Optional HTTP(S) gateway URL or endpoint-profile reference; omitted selects the "
            "configured role/harness default. Authentication and TLS policy are resolved outside "
            "this entry."
        ),
    )

    @field_validator("model")
    @classmethod
    def _provider_model_identifier(cls, value):
        if not isinstance(value, str) or not _MODEL_IDENTIFIER.fullmatch(value):
            raise ValueError(
                "model must use non-empty provider/model-name form (for example "
                "'openai/gpt-5'); provider catalogues are not validated"
            )
        return value

    @field_validator("floor", "ceiling", mode="before")
    @classmethod
    def _canonical_complexity_tier(cls, value):
        if isinstance(value, ComplexityTier):
            return value
        try:
            return ComplexityTier.parse(value)
        except ValueError as exc:
            raise ValueError(
                f"complexity bound must be one of {'|'.join(tier_names())}, got {value!r}"
            ) from exc

    @field_validator("endpoint")
    @classmethod
    def _gateway_or_profile(cls, value):
        if value is None:
            return None
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError(
                "endpoint must be a non-empty HTTP(S) URL or endpoint-profile reference"
            )
        if "://" not in value:
            if not _ENDPOINT_PROFILE.fullmatch(value):
                raise ValueError(
                    "endpoint must be an HTTP(S) URL or endpoint-profile reference containing "
                    "only letters, digits, '.', '_' and '-' (optionally prefixed by 'profile:')"
                )
            return value

        try:
            _HTTP_ENDPOINT.validate_python(value)
        except ValidationError as exc:
            raise ValueError(
                "endpoint URL must be absolute and use a supported http or https scheme"
            ) from exc
        parsed = urlsplit(value)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError(
                "endpoint URL must not embed authentication; resolve credentials outside the "
                "routing tier entry"
            )
        return value

    @model_validator(mode="after")
    def _ordered_bounds(self):
        if self.floor > self.ceiling:
            raise ValueError(f"floor {self.floor.name} must not exceed ceiling {self.ceiling.name}")
        return self

    @field_serializer("floor", "ceiling")
    def _serialize_complexity_tier(self, value: ComplexityTier) -> str:
        return value.name


class RoutingConfig(_Section):
    """Complexity-to-model routing intent; selection behavior belongs to routing readers."""

    policy: Literal["loose", "strict"] = Field(
        "loose",
        description=(
            "Resolution policy when no configured interval matches: loose (default, permit the "
            "reader's fallback) or strict (require an explicit match)."
        ),
    )
    tiers: list[RoutingTierConfig] = Field(
        default_factory=list,
        description="Ordered model routes with inclusive complexity floor/ceiling bounds.",
    )


#: An attest key's name: a lowercase slug, stable because receipts and ledger records cite it.
_ATTEST_KEY_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


class AttestKeyResourcesConfig(_Section):
    """Optional per-key validation reservation (bh-9oc32): REPLACES the code default for the key.

    Absent means the default in ``beadhive.validation_reservations``; there is no field-wise
    merge, so an override states the whole reservation."""

    cpu_min: float = Field(..., ge=0, description="CPUs that must be free before the key starts.")
    cpu_max: float = Field(..., ge=0, description="Most CPUs the broker may grant (speedup knee).")
    memory_mb: int = Field(
        ..., ge=0, description="Memory in MiB at cpu_max, including tmpfs scratch."
    )
    pools: dict[str, int] = Field(
        default_factory=dict,
        description="Named pool amounts, e.g. {'dolt-servers': 2}.",
    )
    expected_s: float | None = Field(
        None, gt=0, description="Expected wall seconds; absent uses the measured default."
    )

    @model_validator(mode="after")
    def _ordered(self) -> AttestKeyResourcesConfig:
        if self.cpu_max < self.cpu_min:
            raise ValueError("attest key resources need cpu_min <= cpu_max")
        if any(amount < 0 for amount in self.pools.values()):
            raise ValueError("attest key resources pool amounts must be non-negative")
        return self


class AttestKeyConfig(_Section):
    """One attest key (Attested Green ADR, Amendment 1): an OPAQUE command bh runs verbatim and
    never parses, an execution state, an evidence policy, and per-backend selectors only the
    named impact backend reads."""

    name: str = Field(
        ...,
        description=(
            "Stable key name, a lowercase slug (letters, digits, '.', '_', '-'). Receipts and "
            "verdict records cite it."
        ),
    )
    cmd: str = Field(
        ...,
        min_length=1,
        description="The command, run verbatim like validate_cmd. bh never parses it.",
    )
    policy: Literal["required", "optional"] = Field(
        "required",
        description=(
            "required (default) blocks when the key is absent or red | optional passes when "
            "absent but still blocks on a real failure."
        ),
    )
    enabled: bool = Field(
        True,
        description=(
            "Whether this key executes. Disabled keys are deliberately absent: they neither "
            "run, block, satisfy the aggregate, nor produce carryable proof."
        ),
    )
    disabled_reason: str | None = Field(
        None,
        description="Required non-blank operator reason whenever enabled is false.",
    )
    disabled_until: datetime.datetime | None = Field(
        None,
        description=(
            "Optional timezone-aware expiry. Once reached, a disabled key automatically runs "
            "again (fail-closed) even while enabled remains false."
        ),
    )
    resources: AttestKeyResourcesConfig | None = Field(
        None,
        description=(
            "Optional validation reservation for this key (cpu_min, cpu_max, memory_mb, pools). "
            "Absent uses the built-in per-key default. Never part of the command or its hash."
        ),
    )
    selectors: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Opaque {backend: selector} map (e.g. a build-graph tag) read only by that impact "
            "backend. A key with no selector for the active backend is invalidated by any "
            "change — give none to a key that reads git metadata. A `pants` selector is "
            "ignored: the Pants backend was removed (bh-l9c12c)."
        ),
    )

    @field_validator("name")
    @classmethod
    def _slug_name(cls, v):
        if not _ATTEST_KEY_NAME.fullmatch(v):
            raise ValueError(f"attest key name must be a lowercase slug (a-z0-9._-): {v!r}")
        return v

    @field_validator("cmd")
    @classmethod
    def _non_blank_cmd(cls, v):
        if not v.strip():
            raise ValueError("attest key cmd must not be blank")
        return v

    @field_validator("disabled_until")
    @classmethod
    def _aware_disabled_until(cls, v):
        if v is not None and (v.tzinfo is None or v.utcoffset() is None):
            raise ValueError("attest key disabled_until must include a timezone")
        return v

    @model_validator(mode="after")
    def _disabled_has_reason(self) -> AttestKeyConfig:
        if not self.enabled and not (self.disabled_reason or "").strip():
            raise ValueError("disabled attest key requires a non-blank disabled_reason")
        return self

    def is_disabled(self, at: datetime.datetime | None = None) -> bool:
        """Whether the execution disable is active at ``at`` (UTC now by default).

        Expiry deliberately fails closed: at or after ``disabled_until`` the key is enabled
        again, even if an operator forgot to clean up the stale disable metadata.
        """
        if self.enabled:
            return False
        if self.disabled_until is None:
            return True
        now = at or datetime.datetime.now(datetime.UTC)
        return now < self.disabled_until


class AttestImpactConfig(_Section):
    """Which impact resolver backend decides which keys a change invalidates."""

    backend: str = Field(
        "native-full",
        description=(
            "Impact resolver backend. native-full (default) invalidates every key on every "
            "change — today's all-or-nothing gate, byte for byte. Any other name must be a "
            "backend bound on this host; an unavailable one degrades to native-full. "
            "`pants` was REMOVED: it degrades to native-full with a notice; use native-full."
        ),
    )
    timeout_seconds: float = Field(
        300.0,
        gt=0,
        description=(
            "Wall-clock budget for one backend answer; a slower answer is discarded and the "
            "resolution falls back to native-full."
        ),
    )
    on_unresolved: Literal["fallback", "strict"] = Field(
        "fallback",
        description=(
            "Policy when the impact resolver cannot answer. fallback (the production default) "
            "runs every key; strict is a development diagnostic that exits before any key runs."
        ),
    )

    @field_validator("backend")
    @classmethod
    def _slug_backend(cls, v):
        if not _ATTEST_KEY_NAME.fullmatch(v):
            raise ValueError(f"impact backend must be a lowercase slug (a-z0-9._-): {v!r}")
        return v


class AttestTrivialConfig(_Section):
    """A POLICY short-circuit: changes whose every path is trivially non-behavioral run a
    reduced key set instead of the full one.

    This is deliberately NOT an impact-resolver concern. A receipt answers "what did this
    change touch", proved from ownership and selectors; this answers "what do we choose to
    test", which carries no proof at all. Keeping them apart is what stops a policy skip from
    being recorded as carried evidence: the keys this drops are treated exactly like a
    disabled key -- they neither run, block, satisfy the aggregate, nor produce carryable
    proof, so `attested_green` still refuses to call the revision fully attested."""

    enabled: bool = Field(
        False,
        description=(
            "Whether the trivial-change short-circuit applies. Off by default: a hive must "
            "choose to trade coverage for latency."
        ),
    )
    paths: list[str] = Field(
        default_factory=list,
        description=(
            "fnmatch glob patterns, matched against every changed path. The short-circuit "
            "applies ONLY when EVERY changed path matches one of them, so a single unmatched "
            "path restores the normal route. NOTE: these are fnmatch patterns, not pathlib "
            "globs -- '*' CROSSES directory separators and '**' has no special meaning, so "
            "'docs/*.md' matches any depth and 'docs/*' also matches 'docs/schemas/x.json'. "
            "Prefer the narrowest extension-anchored pattern you can write; the semantic "
            "triage exists to veto a pattern that turns out broader than intended."
        ),
    )
    keys: list[str] = Field(
        default_factory=list,
        description=(
            "Key names that still run for a trivial change. Every other key is skipped by "
            "policy. An empty list disables the short-circuit rather than skipping everything."
        ),
    )


class AttestVersionBumpConfig(_Section):
    """CARRY the parent's behaviour-key verdicts through a version-only release bump.

    Unlike ``trivial`` (a policy skip that leaves the revision not fully attested), this is
    evidence: when HEAD differs from its single, attested-green parent ONLY by a version bump
    (two judges must agree: these path globs AND a content judge that parses the diff), the
    named keys are carried from the parent tree and recorded as carried, with the parent tree
    and the judge record in the receipt. Every other key runs normally."""

    enabled: bool = Field(
        False,
        description=(
            "Whether a version-only bump carries the parent's verdicts. Off by default: a hive "
            "must opt in."
        ),
    )
    paths: list[str] = Field(
        default_factory=lambda: ["CHANGELOG.md", "pyproject.toml", "uv.lock", "server.json"],
        description=(
            "fnmatch globs; EVERY changed path must match one (path judge). The content judge "
            "additionally requires the diff to be a version bump only."
        ),
    )
    keys: list[str] = Field(
        default_factory=list,
        description=(
            "Key names whose parent verdict is carried (the behaviour keys, e.g. integration, "
            "stateful, demos, architecture-contracts, root-composition). Keys not named run "
            "normally. An empty list disables the policy."
        ),
    )


class AttestSemanticConfig(_Section):
    """Optional fail-closed policy selector for attest keys.

    The command is an adviser, not an evidence backend: skipped keys produce no carryable
    proof.  It receives ``--base`` and ``--head`` and must emit the ``jevwrap/select/1`` JSON
    envelope.  Any absence, error, timeout, or malformed/partial answer selects every key.
    """

    enabled: bool = False
    command: str = Field("jevwrap select", min_length=1)
    timeout_seconds: float = Field(30.0, gt=0)


class AttestConfig(_Section):
    """The attest key catalog and impact resolver (Attested Green ADR, Amendment 1). Absent (the
    default) is today's behavior: no keys, native-full."""

    keys: list[AttestKeyConfig] = Field(
        default_factory=list,
        description="Named attest keys, each an opaque command with a policy and selectors.",
    )
    impact: AttestImpactConfig = Field(
        default_factory=AttestImpactConfig,
        description="Impact resolver backend selection.",
    )
    trivial: AttestTrivialConfig = Field(
        default_factory=AttestTrivialConfig,
        description="Policy short-circuit for trivially non-behavioral changes.",
    )
    version_bump: AttestVersionBumpConfig = Field(
        default_factory=AttestVersionBumpConfig,
        description="Carry the parent's verdicts through a content-checked version-only bump.",
    )
    semantic: AttestSemanticConfig = Field(
        default_factory=AttestSemanticConfig,
        description="Advisory semantic key selection; never produces carryable proof.",
    )

    drift_check: str | None = Field(
        None,
        description=(
            "Opt-in runtime catalog drift check (attest-keys ADR, 3.6): an OPAQUE command bh runs "
            "at the evaluated revision's checkout with the live catalog (name, cmd, enabled) as "
            "JSON on stdin. Exit 0 means no drift; anything else is drift. Unset (the default) "
            "runs nothing."
        ),
    )
    drift_check_timeout_seconds: float = Field(
        60.0,
        gt=0,
        description="Seconds the drift-check command may run before it counts as drift.",
    )

    @field_validator("drift_check")
    @classmethod
    def _drift_check_not_blank(cls, v):
        if v is not None and not v.strip():
            raise ValueError("attest drift_check must not be blank")
        return v

    @field_validator("keys")
    @classmethod
    def _unique_names(cls, v):
        names = [key.name for key in v]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"duplicate attest key names: {duplicates}")
        return v


class GateCarryConfig(_Section):
    """High-water carry source discovery (attest-keys ADR, section 3.5).

    A carry's source is always a current green run of the key (its *root*). With high-water
    discovery the evaluator may also try the root that a valid carried record on the receipt
    base points at, and the newest same-command green roots within TTL, each re-proven by one
    receipt spanning root to head. The root's age and TTL are kept; nothing is refreshed."""

    high_water: bool | None = Field(
        None,
        description=(
            "Discover carry roots beyond the receipt base. Unset follows work.gate.model: on "
            "under `keys`, off otherwise (single-hop sourcing, today's behaviour). false "
            "restores single-hop sourcing explicitly."
        ),
    )
    max_roots: int = Field(
        3,
        ge=0,
        description=(
            "Newest same-command green runs within TTL tried as carry roots per key, after the "
            "base's own root. 0 disables that ledger scan."
        ),
    )


class ValidationPriorityConfig(_Section):
    """Best-effort host scheduling controls for validation subprocesses."""

    enabled: bool = Field(
        True,
        description=(
            "Apply reduced CPU and I/O scheduling priority when host facilities are available. "
            "BH_VALIDATION_PRIORITY temporarily overrides this setting."
        ),
    )
    nice: int = Field(
        10,
        ge=0,
        le=19,
        description="Process nice level. Only non-negative values are accepted.",
    )
    ionice_class: Literal[2, 3] = Field(
        2,
        description=(
            "Linux I/O scheduling class: 2 is best-effort; 3 is idle. "
            "Realtime class 1 is intentionally rejected."
        ),
    )
    ionice_priority: int = Field(
        7,
        ge=0,
        le=7,
        description=(
            "Best-effort I/O priority from 0 (highest) to 7 (lowest); ignored for idle class 3."
        ),
    )


_MEMORY_SIZE = re.compile(r"^(?:\d+(?:\.\d+)?%|\d+[KMGT]?|infinity|none)?$", re.IGNORECASE)


def _memory_size(value: object, *, name: str, allow_zero: bool) -> str:
    """Validate one systemd-style memory size: bytes, K/M/G/T, a % of RAM, or none."""
    text = str(value).strip()
    if isinstance(value, bool) or not _MEMORY_SIZE.match(text):
        raise ValueError(
            f"{name} must be bytes, a K/M/G/T size, a percentage of RAM, or none: {value!r}"
        )
    if text.endswith("%") and not 0 < float(text[:-1]) <= 100:
        raise ValueError(f"{name} percentage must be greater than 0 and at most 100")
    if not allow_zero and text and text[0].isdigit() and float(text.rstrip("%KMGTkmgt")) == 0:
        raise ValueError(f"{name} must be greater than zero; use none to disable it")
    return text


class ValidationMemoryConfig(_Section):
    """Memory bounds and memory-aware admission for validation subprocesses (bh-jg7fy)."""

    enabled: bool = Field(
        True,
        description=(
            "Bound validation memory in the user systemd scope and wait for the admission floor. "
            "BH_VALIDATION_MEMORY temporarily overrides this setting."
        ),
    )
    memory_high: str = Field(
        "50%",
        description=(
            "Scope MemoryHigh: reclaim/throttle threshold as bytes, a K/M/G/T size, a percentage "
            "of physical RAM, or none."
        ),
    )
    memory_max: str = Field(
        "60%",
        description=(
            "Scope MemoryMax: the kernel OOM-kills inside the scope above this bound. Bytes, a "
            "K/M/G/T size, a percentage of physical RAM, or none."
        ),
    )
    memory_swap_max: str = Field(
        "0",
        description=(
            "Scope MemorySwapMax so an over-limit run is killed instead of swapping; none "
            "leaves swap unbounded."
        ),
    )
    admission_floor: str = Field(
        "10%",
        description=(
            "Wait before starting until MemAvailable is at least this size (bytes, K/M/G/T, or a "
            "percentage of RAM); 0 or none disables. BH_VALIDATION_MEMORY_FLOOR overrides it."
        ),
    )
    admission_timeout_seconds: float = Field(
        1800.0,
        ge=0,
        description=(
            "Give up (not started, exit 75) after waiting this long for the floor; 0 waits "
            "indefinitely."
        ),
    )
    admission_poll_seconds: float = Field(
        5.0,
        gt=0,
        description="Seconds between MemAvailable samples while waiting for the floor.",
    )

    @field_validator("memory_high", "memory_max", mode="before")
    @classmethod
    def _limit(cls, value, info):
        return _memory_size(value, name=info.field_name, allow_zero=False)

    @field_validator("memory_swap_max", "admission_floor", mode="before")
    @classmethod
    def _bound(cls, value, info):
        return _memory_size(value, name=info.field_name, allow_zero=True)


class AgentAdmissionConfig(_Section):
    """Memory admission for ``bh work claim``/``assign`` (bh-1v6c71); off by default."""

    enabled: bool = Field(
        False,
        description=(
            "Refuse `bh work claim` and `bh work assign` while the host is short of memory, so "
            "parallel dispatchers cannot drive it into OOM. Off by default."
        ),
    )
    floor: str = Field(
        "10%",
        description=(
            "Refuse when MemAvailable is below this size (bytes, K/M/G/T, or a percentage of "
            "RAM); 0 or none disables the check."
        ),
    )
    tmpfs_max: str = Field(
        "none",
        description=(
            "Refuse when RAM-backed shared memory (Shmem, which counts tmpfs scratch) exceeds "
            "this size (bytes, K/M/G/T, or a percentage of RAM); none disables the check."
        ),
    )

    @field_validator("floor", "tmpfs_max", mode="before")
    @classmethod
    def _bound(cls, value, info):
        return _memory_size(value, name=info.field_name, allow_zero=True)


class ContainerProbeConfig(_Section):
    """Post-landing merge-tree probe of every active epic container (bh-bqx9k2); off by
    default."""

    enabled: bool = Field(
        False,
        description=(
            "After each landing on the integration branch, probe every active top-level epic "
            "container with `git merge-tree` and report clean, generated-only or code conflicts "
            "in the landing output and to its dispatcher (epic comment and refresh-probe state). "
            "Off by default."
        ),
    )
    auto_refresh: bool = Field(
        False,
        description=(
            "Refresh a container whose probe merges cleanly through the lifecycle refresh (the "
            "`bh work refresh` path, canonical refresh bubble). Off by default: report only."
        ),
    )
    generated_globs: list[str] = Field(
        default_factory=list,
        description=(
            "Globs (fnmatch) naming generated files: a conflict whose every path matches one is "
            "reported as generated-only, any other conflict as code."
        ),
    )


class ValidationDiskConfig(_Section):
    """Free-disk admission floor for validation runs (bh-0mif2a)."""

    enabled: bool = Field(
        True,
        description="Refuse to start a run when a filesystem it writes is below its floor.",
    )
    floor: str = Field(
        "10G",
        description=(
            "Minimum free space on each filesystem a run writes (worktree root, uv cache, "
            "BH_HOME, TMPDIR): bytes, K/M/G/T, or a percentage of that filesystem; 0 or none "
            "disables. Below it the run is refused, exit 2. BH_VALIDATION_DISK_FLOOR overrides "
            "it per invocation."
        ),
    )
    floors: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Per-target floor overriding `floor`; keys: worktree, uv_cache, bh_home, tmpdir."
        ),
    )
    paths: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Per-target path overriding where that filesystem is measured; same keys as `floors`."
        ),
    )

    @field_validator("floor", mode="before")
    @classmethod
    def _floor(cls, value, info):
        return _memory_size(value, name=info.field_name, allow_zero=True)

    @field_validator("floors", "paths")
    @classmethod
    def _targets(cls, value, info):
        unknown = set(value) - {"worktree", "uv_cache", "bh_home", "tmpdir"}
        if unknown:
            raise ValueError(
                f"{info.field_name} has unknown target(s): {', '.join(sorted(unknown))}"
            )
        if info.field_name == "floors":
            for key, size in value.items():
                _memory_size(size, name=f"floors.{key}", allow_zero=True)
        return value


class ValidationUvReclaimConfig(_Section):
    """Reclaim per-tree workspace-package builds from the uv cache (bh-kybeap)."""

    enabled: bool = Field(
        True,
        description="Run `uv cache clean <workspace packages>` when the uv cache disk runs low.",
    )
    trigger_free: str = Field(
        "30G",
        description=(
            "Reclaim at admission when the uv cache filesystem has less free space than this "
            "(bytes, K/M/G/T or a percentage); 0 or none never reclaims. "
            "BH_VALIDATION_UV_RECLAIM=0 disables it per invocation."
        ),
    )
    timeout_seconds: int = Field(
        600,
        ge=1,
        description="Longest to wait on uv's cache lock (uv waits politely; never --force).",
    )
    extra_packages: list[str] = Field(
        default_factory=list,
        description="Package names cleaned in addition to those derived from the uv workspace.",
    )
    quiesce_locks: list[str] = Field(
        default_factory=list,
        description=(
            "Lane lock files that must all be free, like the host validation slots, before a "
            "reclaim; each is held exclusively for the clean and a held one defers it. "
            "BH_VALIDATION_UV_RECLAIM_LOCKS adds more per invocation (os.pathsep-separated)."
        ),
    )

    @field_validator("trigger_free", mode="before")
    @classmethod
    def _trigger(cls, value, info):
        return _memory_size(value, name=info.field_name, allow_zero=True)


class ValidationBrokerBudgetConfig(_Section):
    """`work.validation_broker.budget` — the most the local engine may grant at once (bh-qrixp)."""

    cpu: float = Field(
        0.0,
        ge=0,
        description="CPUs the local engine may grant at once; 0 means every CPU this host reports.",
    )
    memory: str = Field(
        "100%",
        description=(
            "Memory the local engine may grant at once: bytes, a K/M/G/T size or a percentage of "
            "RAM. Admission also never exceeds measured MemAvailable less the floor."
        ),
    )
    pools: dict[str, int] = Field(
        default_factory=lambda: {"dolt-servers": 28},
        description=(
            "Named counted pools no sensor can see, e.g. dolt-servers: concurrent Dolt servers "
            "the host's validation keys may hold. A reservation naming an absent pool is refused."
        ),
    )

    @field_validator("memory", mode="before")
    @classmethod
    def _memory(cls, value, info):
        return _memory_size(value, name=info.field_name, allow_zero=False)

    @field_validator("pools")
    @classmethod
    def _non_negative_pools(cls, v):
        for name, amount in v.items():
            if amount < 0:
                raise ValueError(f"work.validation_broker.budget.pools.{name} must be >= 0")
        return v


class ValidationBrokerFloorConfig(_Section):
    """`work.validation_broker.floor` — what the local engine leaves free (the AMBER floor)."""

    cpu: float = Field(0.0, ge=0, description="CPUs held back from the measured CPU count.")
    memory: str = Field(
        "4G",
        description=(
            "Memory held back from measured MemAvailable: bytes, a K/M/G/T size or a percentage "
            "of RAM. The floor is the larger of this and memory_percent."
        ),
    )
    memory_percent: float = Field(
        8.5,
        ge=0,
        le=100,
        description="Memory held back as a percentage of RAM; the larger of the two floors wins.",
    )

    @field_validator("memory", mode="before")
    @classmethod
    def _memory(cls, value, info):
        return _memory_size(value, name=info.field_name, allow_zero=True)


class ValidationBrokerPackerConfig(_Section):
    """`work.validation_broker.packer` — the group-aware packer's knobs (validation-broker ADR)."""

    laggard_first: bool = Field(
        True, description="Within a gate, start the longest expected key first."
    )
    laggard_flex: bool = Field(
        True,
        description="Offer each gate's laggard spare CPU up to cpu_max before the headroom rule.",
    )
    easy: bool = Field(
        True,
        description="Generalised EASY backfill: a backfill never delays a reserved blocked key.",
    )
    headroom_cpu: float = Field(
        8.0, ge=0, description="CPUs held back from flexible grants for keys other than a laggard."
    )
    group_major: bool = Field(
        False,
        description=(
            "Reorder waiting gates by queued work minus aging x time waited; off admits gates "
            "in arrival order within a priority class."
        ),
    )
    aging: float = Field(
        4.0, ge=0, description="Work-seconds forgiven per second waited; only with group_major."
    )


class ValidationBrokerRootConfig(_Section):
    """One `work.validation_broker.roots` entry — a bounded execution root (bh-mf1o4)."""

    path: str = Field(
        ...,
        description=(
            "Absolute directory (~ expands) the local engine may place key runs on. Each run's "
            "clean checkout and isolation fence TMPDIR scratch both live under it."
        ),
    )
    kind: Literal["disk", "tmpfs"] = Field(
        ...,
        description="disk, or tmpfs: a RAM-backed root whose usage also counts against memory.",
    )
    max_bytes: str = Field(
        ...,
        description=(
            "The most the root's runs may reserve at once: bytes or a K/M/G/T size. Admission "
            "also never exceeds the filesystem's measured free space."
        ),
    )

    @field_validator("path")
    @classmethod
    def _absolute(cls, v):
        if not os.path.isabs(os.path.expanduser(v)):
            raise ValueError(f"work.validation_broker.roots path must be absolute: {v!r}")
        return v

    @field_validator("max_bytes", mode="before")
    @classmethod
    def _size(cls, value, info):
        text = _memory_size(value, name=info.field_name, allow_zero=False)
        if not text or text.endswith("%") or text.lower() in ("none", "infinity"):
            raise ValueError("max_bytes must be bytes or a K/M/G/T size greater than zero")
        return text


class ValidationBrokerConfig(_Section):
    """`work.validation_broker` — which engine admits validation jobs (bh-qrixp, opt-in)."""

    engine: Literal["slots", "local"] = Field(
        "slots",
        description=(
            "slots (default) keeps today's host file-lock slots exactly; local is the in-process "
            "reservation broker. BH_VALIDATION_BROKER_ENGINE temporarily overrides it. A local "
            "engine that is misconfigured, unavailable or failing falls back to slots, loudly."
        ),
    )
    budget: ValidationBrokerBudgetConfig = Field(
        default_factory=ValidationBrokerBudgetConfig,
        description="The local engine's configured budget (cpu, memory, named pools).",
    )
    floor: ValidationBrokerFloorConfig = Field(
        default_factory=ValidationBrokerFloorConfig,
        description="What the local engine leaves free of measured availability.",
    )
    packer: ValidationBrokerPackerConfig = Field(
        default_factory=ValidationBrokerPackerConfig,
        description="Ordering, backfill and flexible-grant knobs of the local engine.",
    )
    repoll_seconds: float = Field(
        1.0,
        gt=0,
        description="Seconds between availability re-reads while a local-engine client waits.",
    )
    roots: list[ValidationBrokerRootConfig] = Field(
        default_factory=list,
        description=(
            "Execution roots (bh-mf1o4, local engine only), in preference order. Each key run "
            "is placed on exactly one root holding its checkout and fence scratch. Empty "
            "(default): runs use today's locations."
        ),
    )
    setup: list[str] = Field(
        default_factory=lambda: ["uv sync --all-packages --inexact"],
        description=(
            "Local engine only (bh-qhrl6): commands run once in a gate's shared checkout, after "
            "the verify init rules and before any key starts, so no key's own sync changes the "
            "shared environment under another key. A failing command sends the gate's keys to "
            "the sequential slots path. Default: sync every uv workspace package."
        ),
    )

    @field_validator("setup")
    @classmethod
    def _setup_commands(cls, v):
        if any(not command.strip() for command in v):
            raise ValueError("work.validation_broker.setup commands must be non-empty")
        return v

    @model_validator(mode="after")
    def _distinct_roots(self):
        paths = [os.path.normpath(os.path.expanduser(root.path)) for root in self.roots]
        for i, first in enumerate(paths):
            for second in paths[i + 1 :]:
                if os.path.commonpath([first, second]) in (first, second):
                    raise ValueError(
                        "work.validation_broker.roots must be distinct and not nested: "
                        f"{first} and {second}"
                    )
        return self


#: The remote-validation wire bounds, restated here because config contracts import nothing
#: outside the config module; ``tests/test_validation_remote_contract.py`` pins them equal to
#: ``beadhive.modules.work.domain.remote_validation`` (REF_PREFIX, LEGACY_REF_PREFIX,
#: MAX_PARALLEL, DEFAULT_MAX_PARALLEL, MAX_SHARDS).
#:
#: The default ``ref_base`` (bh-am7yv4): the namespace every validate ref is pushed, force-updated
#: and pruned under unless ``ref_base`` names another one.  ``ref_prefix`` defaults to the
#: effective ``ref_base``, so this is also the default ref prefix.
REMOTE_VALIDATION_REF_BASE = "refs/heads/bh/validate/"
REMOTE_VALIDATION_REF_PREFIX = REMOTE_VALIDATION_REF_BASE
#: The namespace the lane used before ``ref_base`` existed.  Only the one-window migration sweep
#: (docs/runbooks/validation-routing-migration.md) ever deletes from it, and only exact
#: ``<bead>-<12 hex>`` names directly under it.
REMOTE_VALIDATION_LEGACY_REF_BASE = "refs/heads/validate/"
#: The sub-prefix of a routing entry's ``ref_prefix`` its advisory SHADOW requests are pushed
#: under, so a shadow never shares a validate ref with a gate request of the same candidate
#: (bh-gbbdbz).  Gate requests use the ``ref_prefix`` itself.
VALIDATION_SHADOW_REF_DIR = "shadow/"
REMOTE_VALIDATION_MAX_PARALLEL = 20
#: bh-dv4eo Recommendation item 7: a full fan-out is 17 jobs, leaving 3 of the account-shared 20.
REMOTE_VALIDATION_DEFAULT_MAX_PARALLEL = 17
REMOTE_VALIDATION_MAX_SHARDS = 32
_REMOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_REMOTE_REF_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


#: Branches a ``ref_base`` may never equal, contain or sit under: the bh worktree namespace
#: (``wt/bead/...``) and the default integration branch.  A hive's own ``integration_branch`` is
#: checked on the MERGED config, where a fleet ``ref_base`` meets it
#: (:func:`ref_namespace_problems`).
_REF_BASE_RESERVED_BRANCHES: tuple[str, ...] = ("main", "wt")
_BRANCH_REFS = "refs/heads/"


def _ref_segment_ok(part: str) -> bool:
    """One ``/``-separated ref segment that ``git check-ref-format`` accepts, in the narrow
    alphabet the lane uses (no ``..``, no trailing ``.`` or ``.lock``)."""
    return (
        _REMOTE_REF_PART.fullmatch(part) is not None
        and ".." not in part
        and not part.endswith(".")
        and not part.endswith(".lock")
    )


def _refs_overlap(base: str, branch: str) -> bool:
    """Whether a ref under ``base`` (ends in '/') could be, contain or shadow ``branch``: the
    base names the branch itself, a namespace inside it, or a namespace that contains it."""
    head = base[: -len("/")]
    ref = _BRANCH_REFS + branch
    return head == ref or head.startswith(ref + "/") or ref.startswith(base)


def ref_base_problem(v: str, *, integration_branch: str = "main") -> str | None:
    """Why ``v`` cannot be a ``ref_base`` (bh-am7yv4 hard limits), or ``None`` when it can.

    It must start with ``refs/heads/`` and end with ``/``, have at least one non-empty segment
    after ``refs/heads/``, pass ``git check-ref-format`` (each segment in the lane's narrow
    alphabet), and never equal, contain or sit under the integration branch or the bh worktree
    namespace ``refs/heads/wt/``.  ``refs/tags/`` is excluded by the first rule.  These are
    correctness limits, not defaults: a base outside them could overwrite a real branch."""
    if not v.startswith(_BRANCH_REFS):
        return f"must start with {_BRANCH_REFS} (validate refs are branches; never refs/tags/)"
    if not v.endswith("/"):
        return "must end with '/'"
    parts = v[len(_BRANCH_REFS) : -1].split("/")
    if parts == [""]:
        return f"must name at least one namespace segment after {_BRANCH_REFS}"
    if not all(_ref_segment_ok(part) for part in parts):
        return (
            "must be a valid ref name: every segment non-empty, [A-Za-z0-9][A-Za-z0-9._-]*, "
            "no '..', not ending in '.' or '.lock'"
        )
    for branch in dict.fromkeys((*_REF_BASE_RESERVED_BRANCHES, integration_branch)):
        if branch and _refs_overlap(v, branch):
            return (
                f"must not equal, contain or sit under {_BRANCH_REFS}{branch} (the integration "
                "branch and the bh worktree namespace refs/heads/wt/ are never pushed to)"
            )
    return None


def _is_validate_ref_prefix(v: str, base: str = REMOTE_VALIDATION_REF_BASE) -> bool:
    """Whether ``v`` is ``base`` or a sub-prefix of it ending in '/'."""
    tail = v[len(base) :]
    return not (
        not v.startswith(base)
        or not v.endswith("/")
        or any(not _ref_segment_ok(part) for part in tail.split("/")[:-1])
        or ".." in v
        or ".lock/" in v
    )


#: The ``model_dump`` context key that leaves a DERIVED ``ref_base`` / ``ref_prefix`` (one no
#: layer set) out of the dump.  Resolution dumps the defaults layer with it, so the defaults do
#: not pin a derived value that a later layer's ``ref_base`` (or legacy ``ref_prefix``) moves.
DUMP_OMIT_DERIVED = "beadhive.omit_derived"
_REF_NAMESPACE_FIELDS = ("ref_base", "ref_prefix")


def effective_ref_base(ref_base: str | None, ref_prefix: str | None) -> str:
    """The ``ref_base`` a section uses (bh-am7yv4): its own when set; the legacy base
    ``refs/heads/validate/`` when only a ``ref_prefix`` under that legacy base is set (a
    configuration written before ``ref_base`` existed keeps loading and pushing where it did);
    else the default ``refs/heads/bh/validate/``."""
    if ref_base:
        return ref_base
    if ref_prefix and ref_prefix.startswith(REMOTE_VALIDATION_LEGACY_REF_BASE):
        return REMOTE_VALIDATION_LEGACY_REF_BASE
    return REMOTE_VALIDATION_REF_BASE


def _derive_ref_namespace(model: BaseModel) -> None:
    """Fill a ``ref_base`` / ``ref_prefix`` no layer set from the other (``effective_ref_base``;
    ``ref_prefix`` defaults to the effective ``ref_base``).  Stored without marking the field
    set, so an ``exclude_unset`` dump omits it and a re-validation derives it again.  Nothing is
    refused here: whether the prefix sits under the base, and whether the base clears the hive's
    integration branch, are questions about the MERGED config (:func:`ref_namespace_problems`)."""
    fields_set = model.model_fields_set
    prefix = model.ref_prefix if "ref_prefix" in fields_set else None  # type: ignore[attr-defined]
    if "ref_base" not in fields_set:
        object.__setattr__(model, "ref_base", effective_ref_base(None, prefix))
    if prefix is None:
        object.__setattr__(model, "ref_prefix", model.ref_base)  # type: ignore[attr-defined]


def _dump_ref_namespace(model: BaseModel, data: Any, info: Any) -> Any:
    """Drop the derived ``ref_base`` / ``ref_prefix`` from a dump made with
    :data:`DUMP_OMIT_DERIVED` in its context; every other dump is unchanged."""
    if isinstance(data, dict) and (info.context or {}).get(DUMP_OMIT_DERIVED):
        for name in _REF_NAMESPACE_FIELDS:
            if name not in model.model_fields_set:
                data.pop(name, None)
    return data


def ref_namespace_problems(
    field: str, ref_base: str, ref_prefix: str, *, integration_branch: str = "main"
) -> list[str]:
    """Why a MERGED section's validate-ref namespace cannot be pushed to (bh-am7yv4); empty
    when it can.  ``ref_prefix`` must be the effective ``ref_base`` or a sub-prefix of it, and
    the base must clear the hive's own ``integration_branch``.  Each layer is only checked
    field by field at load (shape, ``main``, ``refs/heads/wt/``), because a fleet ``ref_base``
    and a hive ``ref_prefix`` or ``integration_branch`` meet only once the layers are merged."""
    found = []
    if not _is_validate_ref_prefix(ref_prefix, ref_base):
        found.append(
            f"{field}.ref_prefix ({ref_prefix}) must be the effective ref_base ({ref_base}) or "
            "a sub-prefix of it ending in '/'"
        )
    problem = ref_base_problem(ref_base, integration_branch=integration_branch)
    if problem is not None:
        found.append(f"{field}.ref_base ({ref_base}) {problem}")
    return found


class RemoteValidationConfig(_Section):
    """`work.validation_remote` — the opt-in ADVISORY remote validation lane (bh-ggzzgt).

    Off by default. When on, a submit also asks the remote backend to run ``keys`` on the
    submitted tree; the results are stored as advisory records only and never satisfy a gate.
    The wire contract is ``beadhive.modules.work.domain.remote_validation`` (request, verdict,
    artifact names), the backend port ``beadhive.modules.work.contracts.remote_backend`` and the
    runner CLI ``beadhive.bootstrap.remote_validation``. (``work.validation`` is the
    merge-boundary mode string, so this section is its sibling, like ``validation_broker``.)
    """

    enabled: bool = Field(
        False,
        description=(
            "Opt in to advisory remote validation. Off (the default) runs nothing remotely. "
            "Results are advisory: they never satisfy, carry or refuse a gate."
        ),
    )
    backend: Literal["gh-actions"] = Field(
        "gh-actions", description="The remote backend: gh-actions (GitHub-hosted runners)."
    )
    repository: str = Field(
        "",
        description=(
            "owner/name of the repository whose workflow runs the keys and that receives the "
            "validate refs. An enabled section without it starts no run (submit warns)."
        ),
    )
    keys: list[str] = Field(
        default_factory=list,
        description=(
            "Attest keys to run remotely, in order. An enabled section without any starts no run "
            "(submit warns)."
        ),
    )
    shards: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Shards per key, 1 to 32; a key not listed runs unsharded (1). An entry for a key "
            "not in the effective `keys` makes the section unusable (no run starts; submit warns)."
        ),
    )
    max_parallel: int = Field(
        REMOTE_VALIDATION_DEFAULT_MAX_PARALLEL,
        ge=1,
        le=REMOTE_VALIDATION_MAX_PARALLEL,
        description=(
            "Most remote jobs running at once (the workflow's strategy.max-parallel), 1 to 20 "
            "(GitHub Free's concurrent-job limit, shared by every run on the account). Default "
            "17: the full fan-out of bh-dv4eo Recommendation item 7, leaving 3 slots free."
        ),
    )
    ref_base: str = Field(
        REMOTE_VALIDATION_REF_BASE,
        description=(
            "The namespace every validate ref is pushed, force-updated and pruned under "
            "(default refs/heads/bh/validate/; unset with a ref_prefix under the legacy "
            "refs/heads/validate/, it is that legacy base). Must start with refs/heads/, end with "
            "'/', name at least one segment, be a valid ref name, and never equal, contain or sit "
            "under refs/heads/main, refs/heads/wt/ or the hive's integration branch (checked on "
            "the merged config). Changing it means editing the push trigger of the repository's "
            "validate.yml to match (bh doctor flags a mismatch)."
        ),
    )
    ref_prefix: str = Field(
        REMOTE_VALIDATION_REF_PREFIX,
        description=(
            "Ref prefix the validate refs are pushed under: defaults to the effective ref_base; "
            "an explicit value must be ref_base or a sub-prefix of it ending in '/' (checked on "
            "the merged config, so a hive may narrow a fleet ref_base). Anything outside "
            "ref_base is refused."
        ),
    )
    prune_after_days: int = Field(
        7,
        ge=1,
        description="Days a validate ref is kept before it is pruned.",
    )
    prune_interval_hours: int = Field(
        24,
        ge=1,
        description=(
            "Hours between the lane's automatic prune of expired validate refs (after a "
            "successful submit push); one prune per host per interval, kept by a stamp file. "
            "Only refs under the validate prefix are ever deleted; a failure is a warning."
        ),
    )
    git_timeout_seconds: int = Field(
        60,
        ge=1,
        description=(
            "Seconds each git call of the lane (rev-parse, ls-remote, ...) may take before it is "
            "abandoned. A timeout is a warning; the run stays pending for the next poll."
        ),
    )
    push_timeout_seconds: int = Field(
        300,
        ge=1,
        description=(
            "Seconds a git push or fetch of the lane may take before it is abandoned (a "
            "transfer needs longer than a local git call). A timeout is a warning."
        ),
    )
    gh_timeout_seconds: int = Field(
        120,
        ge=1,
        description=(
            "Seconds each gh call of the lane (run list, run view, run download) may take before "
            "it is abandoned. A timeout is a warning; the run stays pending for the next poll."
        ),
    )

    @field_validator("repository")
    @classmethod
    def _owner_name(cls, v: str) -> str:
        parts = v.split("/")
        if v and (len(parts) != 2 or not all(_REMOTE_NAME.fullmatch(p) for p in parts)):
            raise ValueError(f"work.validation_remote.repository must be owner/name: {v!r}")
        return v

    @field_validator("keys")
    @classmethod
    def _key_names(cls, v: list[str]) -> list[str]:
        bad = [key for key in v if not _REMOTE_NAME.fullmatch(key)]
        if bad:
            raise ValueError(f"work.validation_remote.keys has invalid key name(s): {bad}")
        if len(set(v)) != len(v):
            raise ValueError("work.validation_remote.keys must not repeat a key")
        return v

    @field_validator("shards")
    @classmethod
    def _shard_counts(cls, v: dict[str, int]) -> dict[str, int]:
        bad = {
            key: count
            for key, count in v.items()
            if isinstance(count, bool) or not 1 <= count <= REMOTE_VALIDATION_MAX_SHARDS
        }
        if bad:
            raise ValueError(
                f"work.validation_remote.shards must be 1..{REMOTE_VALIDATION_MAX_SHARDS}: {bad}"
            )
        return v

    @field_validator("ref_base")
    @classmethod
    def _ref_base(cls, v: str) -> str:
        problem = ref_base_problem(v)
        if problem is not None:
            raise ValueError(f"work.validation_remote.ref_base {problem}: {v!r}")
        return v

    @field_validator("ref_prefix")
    @classmethod
    def _under_validate(cls, v: str) -> str:
        # A prefix is a base or a namespace inside one, so the base hard limits hold for it too;
        # whether it sits under the EFFECTIVE base is checked on the merged section (problems()).
        problem = ref_base_problem(v)
        if problem is not None:
            raise ValueError(f"work.validation_remote.ref_prefix {problem}: {v!r}")
        return v

    @model_validator(mode="after")
    def _derive_namespace(self):
        _derive_ref_namespace(self)
        return self

    @model_serializer(mode="wrap")
    def _dump(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo) -> Any:
        return _dump_ref_namespace(self, handler(self), info)

    def problems(self, *, integration_branch: str = "main") -> list[str]:
        """Why this EFFECTIVE section cannot drive a remote run (empty when it can, or is off).

        Not a validator: a layer may legitimately carry only part of the section (a fleet
        default with ``repository``, a hive overlay with ``enabled`` and ``keys``), so the
        consumer checks the resolved section before submitting, and refuses (never guesses)
        when this is non-empty.  ``integration_branch`` is the hive's own (``work.
        integration_branch``), which the effective ``ref_base`` must clear
        (:func:`ref_namespace_problems`).
        """
        if not self.enabled:
            return []
        found = ref_namespace_problems(
            "work.validation_remote",
            self.ref_base,
            self.ref_prefix,
            integration_branch=integration_branch,
        )
        if not self.repository:
            found.append("work.validation_remote.repository is not set")
        if not self.keys:
            found.append("work.validation_remote.keys is empty")
        unknown = sorted(set(self.shards) - set(self.keys))
        if unknown:
            found.append(f"work.validation_remote.shards names key(s) not in keys: {unknown}")
        return found

    def shard_count(self, key: str) -> int:
        """Shards for ``key``: its ``shards`` entry, else 1 (unsharded)."""
        return self.shards.get(key, 1)


# ---- work.validation_routing + work.validation_trust (bh-nr83ti) ---------------------------
# Routing ADR (docs/design/validation-routing-adr.md) D1 and D3; trust ADR
# (docs/design/remote-verdict-trust-adr.md) section 8. Both sections are off by default: an
# absent or default section is byte-for-byte today's behaviour.

#: The backend types the v1 routing schema implements (bh-6l46wa scope: stage 1).
VALIDATION_ROUTING_TYPES: tuple[str, ...] = ("local", "gh-actions")
#: Types the routing ADR names but v1 refuses, each with the reason the refusal prints.
VALIDATION_ROUTING_DEFERRED_TYPES: dict[str, str] = {
    "gitea-act": (
        "the gitea-act backend is deferred to a later molecule (routing ADR D3; the stage-1 "
        "molecule bh-6l46wa ships local and gh-actions only)"
    ),
    "hyperqueue": "a reserved type name, not implemented (validation-broker ADR adoption bar)",
    "k8s-kueue": "a reserved type name, not implemented (validation-broker ADR adoption bar)",
}
#: The landing-boundary columns (trust ADR "Terms"), restated because config contracts import
#: nothing outside the config module; the work module's ``Column`` must stay equal to it.
LANDING_COLUMNS: tuple[str, ...] = (
    "submit",
    "merge",
    "molecule",
    "union",
    "postland",
    "finish",
    "finish-exact",
    "release-exact",
)
#: The only columns a trust entry may list in ``accept_at`` or ``shadow_at`` (trust ADR sections
#: 2 and 8; Amendment S1B adds ``finish-exact``, which ``accept_at`` accepts only with ``submit``;
#: Amendment RX adds ``release-exact``; Amendment PE.4 adds ``finish``, which counts only for the
#: merge of one bead onto the integration branch).
TRUST_ACCEPT_COLUMNS: tuple[str, ...] = (
    "submit",
    "merge",
    "finish",
    "finish-exact",
    "release-exact",
)
#: The trust modes (trust ADR section 8): off is today's behaviour byte for byte.
_TrustMode = Literal["off", "shadow", "accept"]
#: Trust ADR Amendment RR: what a gate does with a decided remote red; ``reproduce`` is reserved
#: (RR.6) and refused by the schema until it is built.
_RemoteRedPolicy = Literal["local", "fail"]
TRUST_MODES: tuple[str, ...] = typing.get_args(_TrustMode)
#: The dispatch shape a ``local`` entry hands the trust seam (routing ADR D2, D10).
LOCAL_DISPATCH_SHAPE = "in-process"
#: Default ``timeout`` of a gh-actions entry (routing ADR D3), sized from bh-dv4eo's cold walls.
GH_ACTIONS_DEFAULT_TIMEOUT = "60m"
#: Default ``queue_timeout`` of a gh-actions entry (bh-1ny163): sized for GitHub's queue when
#: parallel dispatches take the account's runners (v0.54.1's release run waited 37 min).
GH_ACTIONS_DEFAULT_QUEUE_TIMEOUT = "60m"
GH_ACTIONS_DEFAULT_WORKFLOW = ".github/workflows/validate.yml"

#: ``fnox:<profile>/<key>``; the key is an identifier, as ``FnoxBroker`` requires (routing ADR D9).
_TOKEN_REF = re.compile(r"fnox:[A-Za-z0-9_-]+/[A-Za-z_][A-Za-z0-9_]*")
#: ``<int>[smh]``; a bare integer is seconds.
_ROUTING_DURATION = re.compile(r"([1-9][0-9]*)([smh])")
_DURATION_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600}
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
#: Values shaped like a credential: a GitHub or GitLab token, or URL userinfo. No routing or
#: trust field ever takes one (routing ADR D9, failure row 21); the refusal never echoes it.
_TOKEN_SHAPE = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{16,}"
    r"|://[^/\s@]+@"
)
_ROUTING_SECTION = "work.validation_routing"
_TRUST_SECTION = "work.validation_trust"
# Mirrors work.domain.remote_validation.NAME_PATTERN (a test pins the equality): the name rule the
# port, the verdict reader and the schema apply to a fence mechanism.
_MECHANISM_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: The name rule every routing/trust name follows, as the refusals print it.
_NAME_RULE = "[A-Za-z0-9][A-Za-z0-9._-]{0,127}"


def _refuse_token_shape(field: str, value: str) -> str:
    """``value``, unless it looks like a credential (refused without echoing it).

    Every string field of `work.validation_routing` and `work.validation_trust` runs through
    this first (routing ADR D9, failure row 21; trust ADR D3): a credential-shaped value is
    refused before any other rule can print it."""
    if _TOKEN_SHAPE.search(value):
        raise ValueError(
            f"{field} holds a value shaped like a credential; secrets are never config values "
            "(use token_ref: fnox:<profile>/<KEY>, routing ADR D9)"
        )
    return value


def routing_name_is_safe(name: object) -> bool:
    """Whether ``name`` may be printed as a routing/trust name: a string, not credential-shaped,
    and matching ``_NAME_RULE``. A finding about any other name prints ``<name>`` instead (the
    trust ADR D3 rule that no message echoes a value that could be a secret)."""
    return (
        isinstance(name, str)
        and not _TOKEN_SHAPE.search(name)
        and _REMOTE_NAME.fullmatch(name) is not None
    )


def _check_name(field: str, name: str) -> str:
    """One routing/trust name: not credential-shaped, and ``_NAME_RULE``. The refusal names the
    field and the rule, never the value."""
    _refuse_token_shape(field, name)
    if not _REMOTE_NAME.fullmatch(name):
        raise ValueError(f"{field} must match {_NAME_RULE}")
    return name


def _check_names(field: str, names: list[str]) -> list[str]:
    """Attest-key-shaped names, none repeated (the landed ``validation_remote.keys`` rule).
    Refusals name the field, the rule and the offending positions, never a value."""
    for name in names:
        _refuse_token_shape(field, name)
    bad = [index for index, name in enumerate(names) if not _REMOTE_NAME.fullmatch(name)]
    if bad:
        raise ValueError(
            f"{field} has invalid name(s) at index {bad}: each must match {_NAME_RULE}"
        )
    if len(set(names)) != len(names):
        raise ValueError(f"{field} must not repeat a name")
    return names


def routing_duration_seconds(value: int | str) -> int:
    """Seconds in a routing duration: an int (seconds) or ``<int>[smh]``; > 0 either way."""
    if isinstance(value, bool):
        raise ValueError("a duration is an int of seconds or <int>[smh], not a boolean")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError(f"a duration must be positive: {value}")
        return value
    match = _ROUTING_DURATION.fullmatch(value)
    if match is None:
        raise ValueError("not a duration (want an int of seconds or <int>[smh], e.g. 45m)")
    return int(match.group(1)) * _DURATION_UNIT_SECONDS[match.group(2)]


class RoutingAccepts(_Section):
    """`accepts` of one routing entry (routing ADR D5): which keys the entry may take.

    v1 has no ``host_brake`` filter: it needs a sensor-backed brake reading (bh-6a76l.3), and is
    refused until then rather than silently matching nothing.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    keys: list[str] | None = Field(
        None,
        description=(
            "Allow-list of attest key names this entry may take. Absent means every key; an "
            "empty list is refused (it can never match). Names must exist in the hive's key "
            "catalog."
        ),
    )
    max_expected_s: float | None = Field(
        None,
        gt=0,
        description=(
            "Match only keys whose expected wall here (the median of the command's newest 20 "
            "local runs, else work.attest.keys[].resources.expected_s) is at most this many "
            "seconds. Absent matches every duration."
        ),
    )
    unknown_duration: Literal["match", "skip"] = Field(
        "skip",
        description=(
            "With max_expected_s set, how a key with no expected wall is treated: skip (the "
            "default; it falls through to the next entry) or match."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _no_host_brake(cls, data):
        if isinstance(data, Mapping) and "host_brake" in data:
            raise ValueError(
                "accepts.host_brake is not implemented in v1: it needs a sensor-backed host "
                "brake reading (bh-6a76l.3); remove it"
            )
        return data

    @field_validator("keys")
    @classmethod
    def _key_list(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        if not v:
            raise ValueError(
                "accepts.keys must not be empty: an empty allow-list never matches (omit it "
                "to accept every key)"
            )
        return _check_names(f"{_ROUTING_SECTION}.backends[].accepts.keys", v)

    def admits(self, key: str) -> bool:
        """Whether ``keys`` lets ``key`` through (duration is the router's, routing ADR D5)."""
        return self.keys is None or key in self.keys


class _RoutingBackendBase(_Section):
    """Fields every routing entry shares (routing ADR D3)."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: str = Field(
        ...,
        description=(
            "Instance name, unique in the list: [A-Za-z0-9][A-Za-z0-9._-]{0,127}. Trust config "
            "(work.validation_trust.<name>) and verdict provenance are keyed by it."
        ),
    )
    enabled: bool = Field(True, description="Skip this entry without deleting it.")
    accepts: RoutingAccepts = Field(
        default_factory=RoutingAccepts, description="Which keys this entry may take."
    )

    @field_validator("name")
    @classmethod
    def _entry_name(cls, v: str) -> str:
        return _check_name(f"{_ROUTING_SECTION}.backends[].name", v)

    @property
    def is_remote(self) -> bool:
        return self.type != "local"  # type: ignore[attr-defined]


class LocalRoutingBackend(_RoutingBackendBase):
    """A ``local`` routing entry: this host's validation broker, whatever engine it selected."""

    type: Literal["local"] = Field(..., description="local: this host's broker (routing ADR D2).")
    max_queued: int | None = Field(
        None,
        ge=0,
        description=(
            "At capacity while the engine's queued count is at least this; absent means never "
            "at capacity (it queues, as today)."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _no_shards(cls, data):
        if isinstance(data, Mapping) and "shards" in data:
            raise ValueError(
                "shards is refused on a local routing entry: local sharding stays inside the key "
                "command (routing ADR D3, D8)"
            )
        return data

    @property
    def dispatch_shape(self) -> str:
        """What the trust seam is told (routing ADR D10): a local run is in-process."""
        return LOCAL_DISPATCH_SHAPE


class GhActionsRoutingBackend(_RoutingBackendBase):
    """A ``gh-actions`` routing entry: GitHub-hosted runners (routing ADR D3)."""

    type: Literal["gh-actions"] = Field(..., description="gh-actions: GitHub-hosted runners.")
    repository: str = Field(
        ...,
        description="owner/name of the repository whose workflow runs the keys (required).",
    )
    workflow: str = Field(
        GH_ACTIONS_DEFAULT_WORKFLOW, description="Repository-relative path of the workflow."
    )
    workflow_name: str = Field(
        "validate", description="The workflow's `name:`, used to correlate its runs."
    )
    runner_labels: list[str] = Field(
        default_factory=list,
        description=(
            "Optional. Not sent on the wire; checked against the workflow's pinned runs-on "
            "(today ubuntu-24.04), so a floating label is reported."
        ),
    )
    token_ref: str | None = Field(
        None,
        description=(
            "fnox:<profile>/<KEY> naming the credential (resolved per call through fnox; never a "
            "literal secret). Absent uses gh's own auth, the landed behaviour."
        ),
    )
    dispatch: Literal["candidate-ref", "main-with-input"] = Field(
        "candidate-ref",
        description=(
            "candidate-ref (the default, phase 1): push the wrapper to ref_prefix and run the "
            "workflow from the candidate's tree; advisory at every column. main-with-input "
            "(phase 2): dispatch the workflow on the integration branch with the candidate's sha "
            "as an input. Passed to the trust seam; only main-with-input can ever count."
        ),
    )
    max_parallel: int = Field(
        REMOTE_VALIDATION_DEFAULT_MAX_PARALLEL,
        ge=1,
        le=REMOTE_VALIDATION_MAX_PARALLEL,
        description=(
            "Most jobs of this entry running at once, 1 to 20 (GitHub Free's account-wide "
            "limit); enabled entries on one owner may sum to at most 20."
        ),
    )
    timeout: int | str = Field(
        GH_ACTIONS_DEFAULT_TIMEOUT,
        description=(
            "Run deadline: an int of seconds or <int>[smh] (default 60m), counted from when the "
            "run is first seen started; the time it waits in GitHub's queue is queue_timeout's."
        ),
    )
    queue_timeout: int | str = Field(
        GH_ACTIONS_DEFAULT_QUEUE_TIMEOUT,
        description=(
            "How long a found run may wait in GitHub's queue, not started yet, before the gate "
            "stops waiting on it: an int of seconds or <int>[smh] (default 60m). Wall-clock, "
            "independent of the poll pacing; a queued dispatched run still shows the workflow's "
            "name as its title and is waited on, never refused as a foreign run."
        ),
    )
    shards: dict[str, int] = Field(
        default_factory=dict,
        description="Shards per key on this entry, 1 to 32; a key not listed runs unsharded.",
    )
    ref_base: str = Field(
        REMOTE_VALIDATION_REF_BASE,
        description=(
            "The namespace this entry's validate refs are pushed, force-updated and pruned under "
            "(default refs/heads/bh/validate/; unset with a ref_prefix under the legacy "
            "refs/heads/validate/, it is that legacy base); the same hard limits as "
            "work.validation_remote.ref_base. A candidate-ref entry's workflow push trigger must "
            "match it."
        ),
    )
    ref_prefix: str = Field(
        REMOTE_VALIDATION_REF_PREFIX,
        description=(
            "Ref prefix the validate refs are pushed under: defaults to the entry's ref_base; an "
            "explicit value must be ref_base or a sub-prefix of it ending in '/' "
            "(workflow_dispatch takes branches only, bh-dv4eo E6)."
        ),
    )
    prune_after_days: int = Field(
        7,
        ge=1,
        description=(
            "Days a validate ref is kept before the entry's automatic prune deletes it; also "
            "how long the route ledger keeps a request whose run never finishes."
        ),
    )
    prune_interval_hours: int = Field(
        24,
        ge=1,
        description=(
            "Hours between the entry's automatic prune of expired validate refs (at a routed "
            "gate); one prune per host per interval, kept by a stamp file. Only refs under the "
            "entry's ref_prefix are ever deleted; a failure is a warning."
        ),
    )
    git_timeout_seconds: int = Field(
        60,
        ge=1,
        description="Seconds each git call of the entry (rev-parse, ls-remote, ...) may take.",
    )
    push_timeout_seconds: int = Field(
        300,
        ge=1,
        description="Seconds a git push or fetch of the entry may take.",
    )
    gh_timeout_seconds: int = Field(
        120,
        ge=1,
        description="Seconds each gh call of the entry (run list, run view, ...) may take.",
    )
    dispatch_lookup_attempts: int = Field(
        40,
        ge=1,
        le=200,
        description=(
            "Reads the post-dispatch run lookup makes (run-name fallback and run view) before "
            "it fails closed, 1 to 200; with dispatch_lookup_delay_seconds a window of "
            "attempts x delay (default 40 x 3 s)."
        ),
    )
    dispatch_lookup_delay_seconds: float = Field(
        3.0,
        ge=0.0,
        le=60.0,
        description="Seconds slept between the post-dispatch run lookup's reads, 0 to 60.",
    )

    @field_validator("repository")
    @classmethod
    def _owner_name(cls, v: str) -> str:
        field = f"{_ROUTING_SECTION}.backends[].repository"
        _refuse_token_shape(field, v)
        parts = v.split("/")
        if len(parts) != 2 or not all(_REMOTE_NAME.fullmatch(p) for p in parts):
            raise ValueError(f"{field} must be owner/name, each part matching {_NAME_RULE}")
        return v

    @field_validator("workflow")
    @classmethod
    def _repo_relative(cls, v: str) -> str:
        _refuse_token_shape(f"{_ROUTING_SECTION}.backends[].workflow", v)
        parts = v.split("/")
        if not v or v.startswith("/") or any(part in ("", ".", "..") for part in parts):
            raise ValueError(
                f"{_ROUTING_SECTION}.backends[].workflow must be a repository-relative path"
            )
        return v

    @field_validator("workflow_name")
    @classmethod
    def _workflow_name(cls, v: str) -> str:
        _refuse_token_shape(f"{_ROUTING_SECTION}.backends[].workflow_name", v)
        if not v.strip():
            raise ValueError(f"{_ROUTING_SECTION}.backends[].workflow_name must not be blank")
        return v

    @field_validator("runner_labels")
    @classmethod
    def _labels(cls, v: list[str]) -> list[str]:
        return _check_names(f"{_ROUTING_SECTION}.backends[].runner_labels", v)

    @field_validator("token_ref")
    @classmethod
    def _fnox_ref(cls, v: str | None) -> str | None:
        if v is not None and not _TOKEN_REF.fullmatch(v):
            # Never echo it: a malformed reference may be a pasted secret.
            raise ValueError(
                f"{_ROUTING_SECTION}.backends[].token_ref must be fnox:<profile>/<KEY> (the key "
                "an identifier); no other form, and never a literal secret"
            )
        return v

    @field_validator("timeout", "queue_timeout", mode="before")
    @classmethod
    def _not_boolean(cls, v):
        if isinstance(v, bool):
            raise ValueError("a duration is an int of seconds or <int>[smh], not a boolean")
        return v

    @field_validator("timeout", "queue_timeout")
    @classmethod
    def _duration(cls, v: int | str) -> int | str:
        routing_duration_seconds(v)
        return v

    @field_validator("shards")
    @classmethod
    def _shard_counts(cls, v: dict[str, int]) -> dict[str, int]:
        _check_names(f"{_ROUTING_SECTION}.backends[].shards", list(v))
        bad = sorted(
            key
            for key, count in v.items()
            if isinstance(count, bool) or not 1 <= count <= REMOTE_VALIDATION_MAX_SHARDS
        )
        if bad:
            # The keys passed the name check above; the counts are never echoed.
            raise ValueError(
                f"{_ROUTING_SECTION}.backends[].shards must be 1..{REMOTE_VALIDATION_MAX_SHARDS} "
                f"per key; refused for key(s): {bad}"
            )
        return v

    @field_validator("ref_base")
    @classmethod
    def _ref_base(cls, v: str) -> str:
        field = f"{_ROUTING_SECTION}.backends[].ref_base"
        _refuse_token_shape(field, v)
        problem = ref_base_problem(v)
        if problem is not None:
            raise ValueError(f"{field} {problem}")
        return v

    @field_validator("ref_prefix")
    @classmethod
    def _under_validate(cls, v: str) -> str:
        field = f"{_ROUTING_SECTION}.backends[].ref_prefix"
        _refuse_token_shape(field, v)
        problem = ref_base_problem(v)
        if problem is not None:
            raise ValueError(f"{field} {problem}")
        return v

    @model_validator(mode="after")
    def _derive_namespace(self):
        _derive_ref_namespace(self)
        return self

    @model_serializer(mode="wrap")
    def _dump(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo) -> Any:
        return _dump_ref_namespace(self, handler(self), info)

    def ref_namespace_problems(self, *, integration_branch: str = "main") -> list[str]:
        """:func:`ref_namespace_problems` for this entry, named by the entry."""
        return ref_namespace_problems(
            f"{_ROUTING_SECTION} entry {self.name!r}",
            self.ref_base,
            self.ref_prefix,
            integration_branch=integration_branch,
        )

    @property
    def dispatch_shape(self) -> str:
        """What the trust seam is told (routing ADR D10): this entry's ``dispatch``."""
        return self.dispatch

    @property
    def owner(self) -> str:
        """The repository owner: the account whose concurrent-job limit this entry draws on."""
        return self.repository.split("/", 1)[0]

    @property
    def timeout_seconds(self) -> int:
        return routing_duration_seconds(self.timeout)

    @property
    def queue_timeout_seconds(self) -> int:
        """How long a found run may stay queued, not started, before the gate gives up on it."""
        return routing_duration_seconds(self.queue_timeout)

    def shard_count(self, key: str) -> int:
        """Shards for ``key`` on this entry: its ``shards`` entry, else 1 (unsharded)."""
        return self.shards.get(key, 1)

    def runner_label_problems(self, runs_on: Sequence[str]) -> list[str]:
        """Each configured runner label the workflow's pinned ``runs-on`` does not carry.

        ``runs_on`` is every label the workflow file's jobs pin; the caller reads the file (bh
        doctor). Empty ``runner_labels`` is never a problem: the field is optional."""
        pinned = set(runs_on)
        return [
            f"{_ROUTING_SECTION} entry {self.name!r}: runner label {label!r} is not a runs-on "
            f"label the workflow {self.workflow} pins ({sorted(pinned)})"
            for label in self.runner_labels
            if label not in pinned
        ]


#: One routing entry, discriminated on ``type`` (routing ADR D3; v1: local and gh-actions).
RoutingBackend = typing.Annotated[
    LocalRoutingBackend | GhActionsRoutingBackend, Field(discriminator="type")
]


class ValidationRoutingConfig(_Section):
    """`work.validation_routing` — priority-ordered placement of attest keys (routing ADR D1, D3).

    Off by default; off is byte-identical to today (no router call, no ledger, no shadow).
    Layered per hive over global with the landed rule: a mapping merges field by field and a
    list replaces the lower layer's list whole, so ``backends`` comes whole, in its own order,
    from the most specific layer that sets it. A host may only set ``enabled: false`` and
    ``fnox_config``. The routing schema has no trust field: whether a verdict counts is
    ``work.validation_trust``'s, read through the trust seam (routing ADR D10).
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enabled: bool = Field(
        False,
        description=(
            "Opt in to routing attest keys across the backends below. Off (the default) is "
            "today's behaviour byte for byte. A host may only turn it off."
        ),
    )
    backends: list[RoutingBackend] = Field(
        default_factory=list,
        description=(
            "Named backend entries in priority order; the first eligible, healthy entry with "
            "capacity takes a key. v1 types: local and gh-actions. A trailing local entry is the "
            "catch-all every gated key needs."
        ),
    )
    advisory_shadow: bool = Field(
        True,
        description=(
            "Send an advisory copy of a gate key to the first remote entry the trust seam "
            "stopped; the gate never waits on it."
        ),
    )
    retry_unknown: int = Field(
        1,
        ge=0,
        le=3,
        description="Retries per key per gate of a pre-execution exit 75 (routing ADR D7).",
    )
    health_ttl_s: float = Field(60, gt=0, description="Seconds a backend health probe is cached.")
    unhealthy_after: int = Field(
        3, ge=1, description="Consecutive exit-75 results from one remote entry before cooldown."
    )
    cooldown_s: float = Field(
        600, gt=0, description="Seconds a remote entry stays unhealthy after the breaker trips."
    )
    fnox_config: str = Field(
        "",
        description=(
            "Absolute path of this host's fnox config, which resolves every token_ref. "
            "Host-local (set it in host.yaml)."
        ),
    )

    @field_validator("backends", mode="before")
    @classmethod
    def _implemented_types(cls, v):
        """Refuse a type v1 does not implement with its reason, before the discriminator's
        generic "does not match any of the expected tags" (routing ADR D3)."""
        if not isinstance(v, list):
            return v
        for index, entry in enumerate(v):
            if not isinstance(entry, Mapping) or "type" not in entry:
                continue
            kind = entry["type"]
            if kind in VALIDATION_ROUTING_TYPES:
                continue
            where = f"{_ROUTING_SECTION}.backends[{index}].type"
            reason = VALIDATION_ROUTING_DEFERRED_TYPES.get(kind) if isinstance(kind, str) else None
            if reason is not None:
                # A deferred type is one of the names above, never a configured secret.
                raise ValueError(f"{where} {kind!r} is refused: {reason}")
            raise ValueError(
                f"{where} must be one of {list(VALIDATION_ROUTING_TYPES)}: the value is unknown"
            )
        return v

    @field_validator("backends")
    @classmethod
    def _unique_names(cls, v):
        names = [entry.name for entry in v]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(f"{_ROUTING_SECTION}.backends names must be unique: {repeated}")
        return v

    @field_validator("fnox_config")
    @classmethod
    def _absolute(cls, v: str) -> str:
        _refuse_token_shape(f"{_ROUTING_SECTION}.fnox_config", v)
        if v and not Path(v).expanduser().is_absolute():
            raise ValueError(f"{_ROUTING_SECTION}.fnox_config must be an absolute path")
        return v

    def backend(self, name: str) -> LocalRoutingBackend | GhActionsRoutingBackend | None:
        """The entry called ``name``, enabled or not; None when the list has no such entry."""
        return next((entry for entry in self.backends if entry.name == name), None)

    def enabled_backends(self) -> list[LocalRoutingBackend | GhActionsRoutingBackend]:
        """The enabled entries, in priority order."""
        return [entry for entry in self.backends if entry.enabled]

    def problems(
        self,
        *,
        validation_remote_enabled: bool = False,
        catalog: Collection[str] | None = None,
        integration_branch: str = "main",
    ) -> list[str]:
        """Why this EFFECTIVE section cannot route (empty when it can, or when it is off).

        Not validators, for the reason ``RemoteValidationConfig.problems`` gives: a layer may
        carry only part of the section. ``validation_remote_enabled`` is the same hive's
        effective ``work.validation_remote.enabled``; ``catalog`` is that hive's attest key
        names (None skips the catalog check); ``integration_branch`` is the hive's own, which
        every gh-actions entry's ``ref_base`` must clear (:func:`ref_namespace_problems`). The
        per-hive trust cross-checks and the router's static route check (routing ADR D4) are
        their own functions.
        """
        if not self.enabled:
            return []
        found = []
        if not self.enabled_backends():
            found.append(f"{_ROUTING_SECTION}.enabled is true but no backend entry is enabled")
        if validation_remote_enabled:
            found.append(
                f"{_ROUTING_SECTION} and work.validation_remote are both enabled: two sources of "
                "truth for one remote (routing ADR D1); disable one"
            )
        for entry in self.backends:
            if isinstance(entry, GhActionsRoutingBackend):
                found.extend(entry.ref_namespace_problems(integration_branch=integration_branch))
                found.extend(self._remote_entry_problems(entry))
        if catalog is not None:
            found.extend(self._catalog_problems(set(catalog)))
        found.extend(self._account_limit_problems())
        found.extend(self._shared_ref_problems())
        return found

    def _remote_entry_problems(self, entry: GhActionsRoutingBackend) -> list[str]:
        """Shards outside ``accepts.keys``; a ``token_ref`` this host cannot resolve."""
        found = []
        unknown = sorted(set(entry.shards) - set(entry.accepts.keys or entry.shards))
        if unknown:
            found.append(
                f"{_ROUTING_SECTION} entry {entry.name!r}: shards names key(s) not in "
                f"accepts.keys: {unknown}"
            )
        if entry.token_ref is not None and not self.fnox_config:
            found.append(
                f"{_ROUTING_SECTION} entry {entry.name!r}: token_ref is set but this host has "
                f"no {_ROUTING_SECTION}.fnox_config to resolve it"
            )
        return found

    def _catalog_problems(self, known: set[str]) -> list[str]:
        """``accepts.keys`` names that the hive's attest catalog does not have."""
        found = []
        for entry in self.backends:
            unknown = sorted(set(entry.accepts.keys or ()) - known)
            if unknown:
                found.append(
                    f"{_ROUTING_SECTION} entry {entry.name!r}: accepts.keys names key(s) not "
                    f"in this hive's attest catalog: {unknown}"
                )
        return found

    def _shared_ref_problems(self) -> list[str]:
        """Enabled gh-actions entries on one repository whose validate refs would collide.

        Each entry pushes gate requests under its ``ref_prefix`` and shadow requests under
        ``<ref_prefix>shadow/``; two entries sharing either namespace would push one candidate's
        wrappers to the same ref, so one overwrites the other (bh-gbbdbz)."""
        owners: dict[tuple[str, str], str] = {}
        found = []
        for entry in self.enabled_backends():
            if not isinstance(entry, GhActionsRoutingBackend):
                continue
            for prefix in (entry.ref_prefix, entry.ref_prefix + VALIDATION_SHADOW_REF_DIR):
                first = owners.setdefault((entry.repository, prefix), entry.name)
                if first != entry.name:
                    found.append(
                        f"{_ROUTING_SECTION} entries {first!r} and {entry.name!r} both push "
                        f"validate refs under {prefix} on one repository: give each its own "
                        "ref_prefix (a shadow uses <ref_prefix>shadow/)"
                    )
                    break
        return found

    def _account_limit_problems(self) -> list[str]:
        """Enabled gh-actions entries on one owner may sum ``max_parallel`` to 20 at most."""
        by_owner: dict[str, int] = {}
        for entry in self.enabled_backends():
            if isinstance(entry, GhActionsRoutingBackend):
                by_owner[entry.owner] = by_owner.get(entry.owner, 0) + entry.max_parallel
        return [
            f"{_ROUTING_SECTION}: enabled gh-actions entries on owner {owner!r} sum "
            f"max_parallel to {total}, above GitHub's account-wide "
            f"{REMOTE_VALIDATION_MAX_PARALLEL}"
            for owner, total in sorted(by_owner.items())
            if total > REMOTE_VALIDATION_MAX_PARALLEL
        ]


class GhActionsTrustPins(_Section):
    """`pins` of a gh-actions trust entry (trust ADR sections 5 and 8). Every pin is compared
    exactly by the verifier; an unset pin fails verification, it never defaults to a pass."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    repository_id: int | None = Field(
        None,
        ge=1,
        description="The numeric GitHub repository id (sourceRepositoryIdentifier).",
    )
    identity: str = Field(
        "",
        description=(
            "The exact certificate identity: https://github.com/<repo>/<workflow path>@refs/"
            "heads/main. Compared whole, never by prefix."
        ),
    )
    source_ref: str = Field(
        "", description="The pinned source ref (sourceRepositoryRef), e.g. refs/heads/main."
    )
    trigger: Literal["workflow_dispatch"] = Field(
        "workflow_dispatch", description="The pinned buildTrigger: workflow_dispatch only."
    )
    trusted_root_sha256: str = Field(
        "", description="sha256 of the pinned Sigstore trusted_root.jsonl (64 lowercase hex)."
    )
    seed_identity: str = Field(
        "",
        description=(
            "The seed workflow's certificate identity (trust ADR Amendment LC, LC.1), e.g. "
            "https://github.com/<owner>/<repo>/.github/workflows/validate-seed.yml@refs/heads/"
            "main: the signer of the leg cache's seed manifests. Never equal to identity, and "
            "always on refs/heads/main. Empty: only cache mode none qualifies (LC.5 rollback)."
        ),
    )

    @field_validator("identity", "seed_identity")
    @classmethod
    def _certificate_identity(cls, v: str, info) -> str:
        field = f"{_TRUST_SECTION}.<name>.pins.{info.field_name}"
        _refuse_token_shape(field, v)
        if v and (not v.startswith("https://github.com/") or "@refs/heads/" not in v):
            raise ValueError(
                f"{field} must be an exact certificate identity "
                "https://github.com/<owner>/<repo>/<workflow path>@refs/heads/<branch>"
            )
        if (
            v
            and info.field_name == "seed_identity"
            and (not v.endswith("@refs/heads/main") or v.count("@refs/heads/") != 1)
        ):
            raise ValueError(
                f"{field} must name exactly one ref, ending @refs/heads/main: only a run of the "
                "seed workflow dispatched on main may produce a seed (trust ADR Amendment LC, LC.1)"
            )
        return v

    @field_validator("source_ref")
    @classmethod
    def _branch_ref(cls, v: str) -> str:
        field = f"{_TRUST_SECTION}.<name>.pins.source_ref"
        _refuse_token_shape(field, v)
        if v and (not v.startswith("refs/heads/") or v == "refs/heads/"):
            raise ValueError(f"{field} must be a full branch ref (refs/heads/<branch>)")
        return v

    @field_validator("trusted_root_sha256")
    @classmethod
    def _digest(cls, v: str) -> str:
        if v and not _SHA256_HEX.fullmatch(v):
            raise ValueError(
                f"{_TRUST_SECTION}.<name>.pins.trusted_root_sha256 must be 64 lowercase hex"
            )
        return v


class ValidationTrustConfig(_Section):
    """One `work.validation_trust.<entry-name>` entry (trust ADR section 8; routing ADR D3).

    Keyed by a routing entry's NAME; global layer only (a per-hive or host-layer value is
    refused, never dropped). Every field left out takes its off value, and ``mode: off`` is
    today's behaviour byte for byte. Only remote types take a trust entry: ``local`` is refused
    (a local entry counts at every column with no trust entry). v1 implements ``gh-actions``;
    ``gitea-act`` is deferred with its backend.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    type: Literal["gh-actions"] = Field(
        ...,
        description=(
            "Must equal the routed entry's type; a hive routing this name with another type is "
            "refused. local is refused; v1 implements gh-actions."
        ),
    )
    mode: _TrustMode = Field(
        "off",
        description=(
            "off (the default; today's behaviour), shadow (verify and record, never count) or "
            "accept (may satisfy the accept_at columns)."
        ),
    )
    accept_at: list[str] = Field(
        default_factory=list,
        description=(
            "Columns an attestation may satisfy: a subset of [submit, merge, finish, "
            "finish-exact, release-exact]; finish, finish-exact and release-exact require "
            "submit; any other column is refused. finish counts only for the merge of one bead "
            "onto the integration branch (trust ADR Amendment PE.4)."
        ),
    )
    shadow_at: list[str] = Field(
        default_factory=list,
        description=(
            "Columns at which verdicts are verified and recorded but never count, under mode "
            "shadow or accept: a subset of [submit, merge, finish, finish-exact, "
            "release-exact], disjoint from accept_at (trust ADR Amendments S1B 1b.6 and RX). Empty "
            "(the default) changes nothing."
        ),
    )
    accept_keys: list[str] = Field(
        default_factory=list,
        description="Attest keys whose verdicts may count; empty (the default) counts none.",
    )
    share: bool = Field(
        False,
        description=(
            "Step 1 of trust ADR Amendment PE: at submit and merge (into an epic branch) a "
            "verified result of this entry counts whatever gate recorded it, and carries to "
            "later code the impact receipt says the key is unaffected by. Counts only under "
            "mode accept, with the column in accept_at. A red for the same tree and command "
            "wins. finish and release are unchanged. False (the default) or removed is the "
            "rollback. An older bh refuses this key: set it only once every host runs a "
            "release that knows it."
        ),
    )
    merge_wait_seconds: int = Field(
        900,
        ge=1,
        le=900,
        description=(
            "With finish in accept_at: the longest the merge of one bead waits for this "
            "entry's remote run, counted from the dispatch (for a run sent ahead by "
            "predispatch, from when the merge starts waiting), before cancelling it and running "
            "the keys locally. The merge slot is held while it waits. At most 900, to leave room "
            "under the 30 minutes after which another host treats the slot as stale; the local "
            "run and a release-lane wait have no bound, so it does not guarantee that. "
            "Under 300 it can give up on a run that is not visible yet. Read "
            "nowhere else."
        ),
    )
    predispatch: bool = Field(
        False,
        description=(
            "Step 2b of trust ADR Amendment PE: after bh work submit passes, send the remote "
            "keys of the predicted merge tree without waiting; the merge waits for a run still "
            "going, before its slot. Needs finish in accept_at."
        ),
    )
    release_push: bool = Field(
        False,
        description=(
            "Step 2 of trust ADR Amendment RX (RX.6), its own switch: the release push "
            "(`just release`'s atomic push of the bump commit with its tag) may accept a "
            "re-verified release-exact attestation of that commit for an accepted key instead "
            "of running it locally. Needs mode accept with release-exact in accept_at, and "
            "every entry accepting release-exact must set it. False (the default) or removed "
            "is the rollback: the push gate is local."
        ),
    )
    max_age: str | None = Field(
        None,
        description=(
            "ISO-8601 duration; absent uses the global verdict TTL. It may only shorten that TTL."
        ),
    )
    fence_mechanisms: list[str] = Field(
        default_factory=list,
        description="Fence mechanisms that count as fenced (e.g. sysctl, apparmor).",
    )
    fence_exempt_keys: list[str] = Field(
        default_factory=list,
        description="Keys with no fenced leg that may report fence state not-applicable.",
    )
    validator_digests: list[str] = Field(
        default_factory=list,
        description="Allow-listed validator digests (64 lowercase hex); empty refuses accept mode.",
    )
    pins: GhActionsTrustPins = Field(
        default_factory=GhActionsTrustPins,
        description="The verifier's identity pins for this entry (trust ADR section 5).",
    )
    on_remote_red: _RemoteRedPolicy = Field(
        "local",
        description=(
            "What a gate (submit, merge, finish-exact) does with a decided remote red of a key "
            "this entry accepts (trust ADR Amendment RR): local (the default; today's behaviour, "
            "the key reruns locally) or fail (the gate fails at once, naming the remote run). "
            "reproduce is reserved and refused until it is built. A red that is not decided "
            "always reruns locally."
        ),
    )
    on_remote_red_keys: dict[str, _RemoteRedPolicy] = Field(
        default_factory=dict,
        description=(
            "Per-key override of on_remote_red, attest-key name -> local | fail; it wins over "
            "on_remote_red for that key only. Empty (the default) overrides nothing."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _yaml_off(cls, data):
        """YAML 1.1 reads a bare ``mode: off`` as false; map that one value back to "off"."""
        if isinstance(data, Mapping) and data.get("mode") is False:
            return {**data, "mode": "off"}
        return data

    @field_validator("type", mode="before")
    @classmethod
    def _trust_type(cls, v):
        if v == "local":
            raise ValueError(
                f"{_TRUST_SECTION}.<name>.type local is refused: a local entry counts at every "
                "column with no trust entry, and may not have one (trust ADR section 8)"
            )
        reason = VALIDATION_ROUTING_DEFERRED_TYPES.get(v) if isinstance(v, str) else None
        if reason is not None:
            raise ValueError(f"{_TRUST_SECTION}.<name>.type {v!r} is refused: {reason}")
        return v

    @field_validator("accept_at", "shadow_at")
    @classmethod
    def _accept_columns(cls, v: list[str], info) -> list[str]:
        field = info.field_name
        outside = [index for index, column in enumerate(v) if column not in TRUST_ACCEPT_COLUMNS]
        if outside:
            raise ValueError(
                f"{_TRUST_SECTION}.<name>.{field} may list only {list(TRUST_ACCEPT_COLUMNS)}; "
                f"refused at index {outside} (trust ADR section 8: molecule, union and "
                "postland never accept a remote verdict; finish, finish-exact and release-exact "
                "are the only main-bound columns)"
            )
        if len(set(v)) != len(v):
            raise ValueError(f"{_TRUST_SECTION}.<name>.{field} must not repeat a column")
        return v

    @field_validator("accept_keys", "fence_exempt_keys")
    @classmethod
    def _names(cls, v: list[str], info) -> list[str]:
        return _check_names(f"{_TRUST_SECTION}.<name>.{info.field_name}", v)

    @field_validator("on_remote_red_keys")
    @classmethod
    def _red_keys(cls, v: dict[str, str]) -> dict[str, str]:
        _check_names(f"{_TRUST_SECTION}.<name>.on_remote_red_keys", list(v))
        return v

    def remote_red_policy(self, key: str) -> str:
        """The resolved remote-red policy of ``key`` (Amendment RR.1): its per-key override,
        else the entry's ``on_remote_red``.  Whether it can take effect is the caller's."""
        return self.on_remote_red_keys.get(key, self.on_remote_red)

    @field_validator("fence_mechanisms")
    @classmethod
    def _mechanisms(cls, v: list[str]) -> list[str]:
        """Adapter names such as ``sysctl`` or ``container-<runtime>`` (trust ADR section 7)."""
        for name in v:
            _refuse_token_shape(f"{_TRUST_SECTION}.<name>.fence_mechanisms", name)
            if not _MECHANISM_NAME_RE.fullmatch(name):
                raise ValueError(
                    f"{_TRUST_SECTION}.<name>.fence_mechanisms entry {name!r} breaks the mechanism "
                    f"name rule {_MECHANISM_NAME_RE.pattern} (letters, digits, '.', '_', '-'; no "
                    "colon or space); spell a container runtime container-<runtime>, "
                    "e.g. container-docker, not container:<runtime>"
                )
        if any(not name or name != name.strip() or " " in name for name in v):
            raise ValueError(
                f"{_TRUST_SECTION}.<name>.fence_mechanisms entries must be non-blank names"
            )
        if len(set(v)) != len(v):
            raise ValueError(f"{_TRUST_SECTION}.<name>.fence_mechanisms must not repeat a name")
        return v

    @field_validator("max_age")
    @classmethod
    def _iso_duration(cls, v: str | None) -> str | None:
        if v is None:
            return v
        try:
            parsed = _TIMEDELTA.validate_python(v)
        except ValidationError:
            raise ValueError(
                f"{_TRUST_SECTION}.<name>.max_age is not an ISO-8601 duration (want PT4H / P1D)"
            ) from None
        if parsed.total_seconds() <= 0:
            raise ValueError(f"{_TRUST_SECTION}.<name>.max_age must be positive")
        return v

    @field_validator("validator_digests")
    @classmethod
    def _digests(cls, v: list[str]) -> list[str]:
        if any(not _SHA256_HEX.fullmatch(digest) for digest in v):
            raise ValueError(
                f"{_TRUST_SECTION}.<name>.validator_digests entries must be 64 lowercase hex"
            )
        if len(set(v)) != len(v):
            raise ValueError(f"{_TRUST_SECTION}.<name>.validator_digests must not repeat a digest")
        return v

    def problems(self, name: str) -> list[str]:
        """The trust ADR section 8 refusals that read more than one field of this entry.

        The one-field refusals (``local`` as a type, a column outside [submit, merge]) are
        validators; the layer refusal and the per-hive checks need more than one entry and live
        with the effective-config checks."""
        found = []
        where = f"{_TRUST_SECTION}.{name if routing_name_is_safe(name) else '<name>'}"
        if self.pins.seed_identity and self.pins.seed_identity == self.pins.identity:
            found.append(
                f"{where}.pins.seed_identity equals pins.identity: a cache seed manifest must be "
                "signed under its own workflow identity, never the verdict signer's (trust ADR "
                "section 1, condition 9)"
            )
        if self.predispatch and "finish" not in self.accept_at:
            found.append(
                f"{where}.predispatch needs finish in accept_at: it sends the runs the merge "
                "onto the integration branch reads (trust ADR Amendment PE.4)"
            )
        if "finish" in self.accept_at and "submit" not in self.accept_at:
            found.append(
                f"{where}.accept_at lists finish without submit: the last gate before main is "
                "the last to trust a remote verdict (trust ADR Amendment PE.4)"
            )
        if "finish-exact" in self.accept_at and "submit" not in self.accept_at:
            found.append(
                f"{where}.accept_at lists finish-exact without submit: the last gate before main "
                "is the last to trust a remote verdict (trust ADR Amendment S1B, decision 6)"
            )
        if "release-exact" in self.accept_at and "submit" not in self.accept_at:
            found.append(
                f"{where}.accept_at lists release-exact without submit: the release gate is the "
                "last to trust a remote verdict (trust ADR Amendment RX, decision 5)"
            )
        if self.release_push and not (self.mode == "accept" and "release-exact" in self.accept_at):
            found.append(
                f"{where}.release_push is set without release-exact accepted (mode accept, "
                "release-exact in accept_at): the release push accepts only on top of step 1 "
                "(trust ADR Amendment RX, RX.6 and RX.8 X8)"
            )
        overlap = [column for column in self.shadow_at if column in self.accept_at]
        if overlap:
            found.append(f"{where}.shadow_at and accept_at must be disjoint; both list {overlap}")
        if self.mode == "accept" and not self.validator_digests:
            found.append(
                f"{where}.validator_digests is empty with mode accept: an empty validator "
                "allow-list refuses accept mode (trust ADR section 4)"
            )
        return found

    def accepts_at(self, column: str) -> bool:
        """Whether this entry's config opts ``column`` in (``mode: accept`` and listed). The type,
        dispatch shape and per-hive bounds are the trust seam's, not this method's."""
        return self.mode == "accept" and column in self.accept_at


def validation_trust_problems(trust: Mapping[str, ValidationTrustConfig]) -> list[str]:
    """Every per-entry refusal of the (global) `work.validation_trust` section, by name."""
    return [problem for name in sorted(trust) for problem in trust[name].problems(name)]


class GatePushConfig(_Section):
    """`work.gate.push` — the pre-push hook's opt-in per-key acceptance (attest-keys ADR 3.8)."""

    model_config = ConfigDict(extra="forbid")

    accept_attested_green: bool = Field(
        False,
        description=(
            "Opt in: the push-main hook also accepts the exact pushed tree when every key required "
            "by its configured profile is current or carried at that tree (selective_validation."
            "attested_green). Off (the default) keeps today's aggregate-command lookup and full "
            "gate byte for byte; an absent or red key, drift, or any error falls through to them."
        ),
    )


#: The recipe-name prefix of a key's check-phase subset (`work.gate.check_subset`, bh-xx29pj).
GATE_CHECK_SUBSET_RECIPE_PREFIX = "check-subset-"


class GateCheckSubsetConfig(_Section):
    """`work.gate.check_subset` — a cheaper `check` run of a key whose full run is remote at
    submit (bh-xx29pj). Only a key whose candidate justfile defines the recipe
    `<recipe_prefix><key>` is concerned; every other key, and every other phase, is unchanged."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        True,
        description=(
            "At `check`, run `just <recipe_prefix><key> <base>` instead of the key's command when "
            "the work.validation_routing entry submit's router tries first for the key (in "
            "priority order, after its accepts.keys and max_expected_s skips) is remote and the "
            "submit profile requires the key, so its full command still runs at submit, before "
            "review and merge. The subset's verdict is recorded under its own command and never "
            "stands in for the key. On by default: the full rust key measured 5.2 min at check "
            "on the factory (bh-xx29pj). false runs the full key at check."
        ),
    )
    recipe_prefix: str = Field(
        GATE_CHECK_SUBSET_RECIPE_PREFIX,
        min_length=1,
        pattern=r"^[A-Za-z0-9_-]+$",
        description=(
            "Prefix of the subset recipe name: key `rust` uses `<prefix>rust`. The recipe takes "
            "one argument, the check's measuring base revision."
        ),
    )


#: The closed lifecycle phase vocabulary a `work.gate.profiles` entry may name (attest-keys
#: ADR 3.2). `default` is not a phase: it is the profile every unlisted phase uses.
GATE_PHASES = (
    "check",
    "submit",
    "review",
    "merge",
    "merge-main",
    "molecule",
    "postland",
    "union",
    "release",
    "push-main",
)
#: The profile value meaning "every active key".
GATE_PROFILE_ALL = "all"
GATE_PROFILE_DEFAULT = "default"


class GateStatefulProbeConfig(_Section):
    """`work.gate.stateful_probe` -- impact-selected stateful tests at check/submit (bh-k4g7z0).

    When a phase's profile leaves the stateful key out, a change that invalidates it still runs
    the test modules it touched plus the hive's declared repo-policy tests, under the stateful
    lane's enforcing data-read guard. The hive declares what to run in an in-tree manifest; a tree
    without one runs nothing extra."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        True,
        description=(
            "Run the stateful probe at the listed phases when the change invalidates the "
            "manifest's stateful key and the gate does not already run that key. false is the "
            "rollback (the phase's profile only, as before)."
        ),
    )
    phases: list[str] = Field(
        default_factory=lambda: ["check", "submit"],
        description="Lifecycle phases that run the probe (names from work.gate.profiles).",
    )
    manifest: str = Field(
        "tests/stateful_probe.toml",
        description=(
            "Repo-relative path of the probe manifest, read from the validated tree: the probe "
            "command, which changed test modules select themselves, and the repo-policy test "
            "groups with the paths that select them. Absent at that tree: no probe."
        ),
    )

    @field_validator("phases")
    @classmethod
    def _known_phases(cls, v):
        unknown = sorted(set(v) - set(GATE_PHASES))
        if unknown:
            raise ValueError(
                f"unknown work.gate.stateful_probe phase(s) {unknown}: "
                f"name one of {list(GATE_PHASES)}"
            )
        return v

    @field_validator("manifest")
    @classmethod
    def _manifest_not_blank(cls, v):
        if not v.strip():
            raise ValueError("work.gate.stateful_probe.manifest must not be blank")
        return v


def _gate_profile_names(value: str | list[str]) -> list[str]:
    return [value] if isinstance(value, str) else list(value)


class GateConfig(_Section):
    """`work.gate` — gate-model settings (attest-keys single-gate ADR, 3.2, 3.5 and 3.8)."""

    model_config = ConfigDict(extra="forbid")

    model: Literal["legacy", "keys"] = Field(
        "legacy",
        description=(
            "Gate model. legacy (the default) runs today's per-phase command strings and every "
            "catalog key at every selective boundary; keys runs each phase's profile through "
            "the selective evaluator, with the runtime catalog drift check and a fallback to "
            "the phase's legacy command on drift. Setting legacy is the rollback."
        ),
    )
    profiles: dict[str, str | list[str]] = Field(
        default_factory=dict,
        description=(
            "Per-phase key profile, consulted only under model: keys. Keys are phases (check, "
            "submit, review, merge, merge-main, molecule, postland, union, release, push-main) "
            "or `default`; values are `all`, a subset name, or an explicit list of key names. "
            "Every phase accepts project-defined profiles and inherits `default` (itself `all` "
            "when unset). Projects determine their own strictness and boundary policy. "
            "A `merge-main` profile wins for a merge onto "
            "the integration branch, else `merge`."
        ),
    )
    subsets: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Named key subsets a profile may reference, e.g. fast: [docs, unit].",
    )
    carry: GateCarryConfig = Field(
        default_factory=GateCarryConfig,
        description="High-water carry source discovery.",
    )
    push: GatePushConfig = Field(default_factory=GatePushConfig)
    check_subset: GateCheckSubsetConfig = Field(
        default_factory=GateCheckSubsetConfig,
        description="The check-phase subset of a key routed remotely at submit (bh-xx29pj).",
    )
    stateful_probe: GateStatefulProbeConfig = Field(
        default_factory=GateStatefulProbeConfig,
        description="Impact-selected stateful tests at check/submit (bh-k4g7z0).",
    )

    @field_validator("profiles")
    @classmethod
    def _known_phases(cls, v):
        unknown = sorted(set(v) - set(GATE_PHASES) - {GATE_PROFILE_DEFAULT})
        if unknown:
            raise ValueError(
                f"unknown gate phase(s) {unknown}: profiles name one of "
                f"{[*GATE_PHASES, GATE_PROFILE_DEFAULT]}"
            )
        for phase, value in v.items():
            names = _gate_profile_names(value)
            if not names:
                raise ValueError(f"work.gate.profiles.{phase} must not be empty")
            for name in names:
                if not _ATTEST_KEY_NAME.fullmatch(name):
                    raise ValueError(
                        f"work.gate.profiles.{phase}: {name!r} is not a lowercase slug"
                    )
        return v

    @field_validator("subsets")
    @classmethod
    def _slug_subsets(cls, v):
        for subset, names in v.items():
            if subset == GATE_PROFILE_ALL or not _ATTEST_KEY_NAME.fullmatch(subset):
                raise ValueError(f"invalid gate subset name {subset!r}")
            if not names:
                raise ValueError(f"work.gate.subsets.{subset} must not be empty")
            for name in names:
                if not _ATTEST_KEY_NAME.fullmatch(name):
                    raise ValueError(f"work.gate.subsets.{subset}: {name!r} is not a key name")
        return v


def gate_reference_errors(
    profiles: Mapping[str, str | list[str]],
    subsets: Mapping[str, list[str]],
    key_names: Sequence[str],
) -> list[str]:
    """Unknown subset or key names in an EFFECTIVE (layered) gate configuration.

    A string profile is `all` or a subset name; a list profile names keys directly. Key names
    are checked only when a catalog is in effect: with no keys the profiles are never consulted
    (a no-catalog hive keeps its `validate_cmd`)."""
    errors: list[str] = []
    known = set(key_names)
    for phase, value in sorted(profiles.items()):
        if isinstance(value, str):
            if value != GATE_PROFILE_ALL and value not in subsets:
                errors.append(f"work.gate.profiles.{phase}: unknown subset {value!r}")
        elif known:
            missing = sorted(set(value) - known)
            if missing:
                errors.append(f"work.gate.profiles.{phase}: unknown key name(s) {missing}")
    if known:
        for subset, names in sorted(subsets.items()):
            missing = sorted(set(names) - known)
            if missing:
                errors.append(f"work.gate.subsets.{subset}: unknown key name(s) {missing}")
    return errors


class WorkIntegrationConfig(_Section):
    """`work.integration` — who executes and publishes the hive's git integration (bh-ktyvw6)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["local", "shared"] = Field(
        "local",
        description=(
            "local (the default) keeps execute and publish with the hive's writer frame. shared, "
            "honoured only under an effective `open` write policy, lets a non-writer frame also "
            "run `next`, `loop`, `submit`, `merge` and `finish` (publish covers the "
            "git verbs only; push_state still publishes only to refs/dolt/frame/<id>), each "
            "command warning once with the accepted merge risk. Under any other policy shared is "
            "inert. Per hive (`managed_repos[].work.integration.mode`) or fleet; honoured as-is "
            "under trusted authority, otherwise it may only tighten (shared -> local), and a "
            "host.yaml override may only tighten."
        ),
    )
    max_retries: int = Field(
        3,
        ge=0,
        description=(
            "Shared mode only: how many times `work merge` / `finish` refetch, re-merge, "
            "revalidate and re-push after losing the lease race on the integration branch "
            "(another frame pushed first). On exhaustion nothing lands and the bead stays "
            "approved. 0 = no retry."
        ),
    )


class WorkConfig(_Section):
    """Integration-plane driver (`bh work`) settings — drives a bead assigned -> merged."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    validate_cmd: str = Field(
        "just check", description="Default validation command for any boundary without an override."
    )
    validation_bypass: bool = Field(
        False,
        description=(
            "Emergency per-hive switch that bypasses validation command execution without "
            "changing configured commands or creating green attestations."
        ),
    )
    validation_slots: int = Field(
        1,
        ge=0,
        description=(
            "Host-wide concurrent validation capacity. One is the safe default; zero disables "
            "admission. BH_VALIDATION_SLOTS temporarily overrides this host-local value."
        ),
    )
    validation_priority: ValidationPriorityConfig = Field(
        default_factory=ValidationPriorityConfig,
        description=(
            "Host scheduling policy for validation children: nice/ionice and a weighted user "
            "systemd scope when available."
        ),
    )
    validation_memory: ValidationMemoryConfig = Field(
        default_factory=ValidationMemoryConfig,
        description=(
            "Host memory policy for validation children: MemoryHigh/MemoryMax in the user "
            "systemd scope and a MemAvailable admission floor."
        ),
    )
    agent_admission: AgentAdmissionConfig = Field(
        default_factory=AgentAdmissionConfig,
        description=(
            "Host memory admission for `bh work claim`/`assign`: refuse, with the numbers, when "
            "MemAvailable is below the floor or tmpfs scratch exceeds its cap. Off by default."
        ),
    )
    container_probe: ContainerProbeConfig = Field(
        default_factory=ContainerProbeConfig,
        description=(
            "After each landing on the integration branch, merge-tree probe every active epic "
            "container and report conflicts early; optionally refresh the clean ones. Off by "
            "default."
        ),
    )
    validation_disk: ValidationDiskConfig = Field(
        default_factory=ValidationDiskConfig,
        description=(
            "Host free-disk floor for validation runs: refuse to start (exit 2) when the "
            "worktree root, uv cache, BH_HOME or TMPDIR filesystem is below it."
        ),
    )
    validation_uv_reclaim: ValidationUvReclaimConfig = Field(
        default_factory=ValidationUvReclaimConfig,
        description=(
            "Host reclaim of per-tree workspace-package builds from the uv cache when its "
            "filesystem runs low (names derived from the uv workspace members)."
        ),
    )
    validation_run_store: Literal["filesystem", "sqlite"] = Field(
        "filesystem",
        description=(
            "HOST-scoped (bh-p65vt6). Which run-record store adapter answers this host's "
            "validation run lookups. filesystem (the default) scans the directory of run "
            "manifests, as before. sqlite adds a derived SQLite index beside the manifests "
            "(<git-private>/validation/index/runs.sqlite3): writes go to the manifest first, "
            "then the index; every answer is verified against the manifests, and a missing, "
            "stale or corrupt index falls back to the scan and is rebuilt. Manifests stay the "
            "truth and the audit trail either way. Read from the HOST config document only."
        ),
    )
    validation_broker: ValidationBrokerConfig = Field(
        default_factory=ValidationBrokerConfig,
        description=(
            "Validation broker engine selection and the local engine's budget, floor and packer "
            "(validation-broker ADR). Opt-in: the default slots engine is today's admission."
        ),
    )
    validation_remote: RemoteValidationConfig = Field(
        default_factory=RemoteValidationConfig,
        description=(
            "Opt-in ADVISORY remote validation (GitHub Actions): which keys run remotely on a "
            "submitted tree, and how. Off by default; results never satisfy a gate."
        ),
    )
    validation_routing: ValidationRoutingConfig = Field(
        default_factory=ValidationRoutingConfig,
        description=(
            "Opt-in priority-ordered placement of attest keys across named backends (local, "
            "gh-actions), routing ADR. Off by default: today's behaviour byte for byte. Has no "
            "trust field; see validation_trust."
        ),
    )
    validation_trust: dict[str, ValidationTrustConfig] = Field(
        default_factory=dict,
        description=(
            "Per routing-entry NAME: whether that entry's remote verdicts may count, and under "
            "which pins (remote-verdict trust ADR section 8). Global layer only: a per-hive or "
            "host value is refused. Every entry defaults to mode off."
        ),
    )
    validation_protocol: Literal["none", "beadhive-validation-result/v1"] = Field(
        "none",
        description=(
            "Explicit opt-in typed runner result protocol. v1 exports "
            "BH_VALIDATION_RESULT_PATH; absent/invalid output remains ordinary process semantics."
        ),
    )
    validation_artifact_root: str = Field(
        "",
        description=(
            "Optional absolute root for durable per-run validation artifacts. "
            "BH_VALIDATION_ARTIFACT_ROOT takes precedence for CI upload staging."
        ),
    )
    validate_subset: str = Field(
        "",
        description=(
            "OPTIONAL template for re-running only NAMED tests, with one required {tests} "
            "placeholder — e.g. `./scripts/isolate --profile gate -- uv run pytest -n auto "
            "--pyargs {tests}`. Absent (the default) is fully supported: no converge loop, every "
            "phase runs whole. "
            "DEVELOPER-LOOP ONLY — never consulted on a run that writes an attestation, because "
            "re-running only the failures until they pass is how a flaky suite gets laundered "
            "into green (attested-green ADR, settled decision 1). See converge.py."
        ),
    )
    always_run: str = Field(
        "",
        description=(
            "OPTIONAL command run before any recorded validation verdict is honored — the small "
            "set a TREE hash cannot vouch for, because it reads git METADATA rather than file "
            "content (`git describe`, commit counts, tag-derived versions). E.g. "
            "`./scripts/isolate --profile gate -- uv run pytest -m always_run`. Spawned opaquely "
            "in the hive's own clone; bh never learns what it selects. Absent (the default) is "
            "fully supported: a hit is honored whole, exactly as before. A non-zero exit REFUSES "
            "the hit and seals the ledger for the rest of the process, so that failure can never "
            "become an attestation (attested-green ADR, git-metadata asterisk; bh-ehmd8). It is "
            "paid on every HIT, so keep it seconds, not minutes."
        ),
    )
    validation: Literal["relaxed", "conservative", "loose"] = Field(
        "relaxed",
        description=(
            "Which merge boundaries re-test the tip: relaxed (submit + assembled-mol pre-land) | "
            "conservative (also after every per-bead merge AND post-land) | loose (skip pre-land)."
        ),
    )
    validate_overrides: dict[str, str] = Field(
        default_factory=dict,
        alias="validate",
        description=(
            "Per-boundary validate_cmd overrides, keyed by phase (submit|merge|molecule|"
            "postland|union), falling back to validate_cmd. A `<phase>-main` key wins when "
            "the op targets the integration branch."
        ),
    )
    demo_cmd: str = Field(
        "", description="How `bh work review --demo` exercises the feature (default none)."
    )
    review_gate: str = Field(
        "human", description="bd gate type opened at submit: human | timer | gh:run | gh:pr."
    )
    routing: RoutingConfig = Field(
        default_factory=RoutingConfig,
        description="Complexity-tier model routing intent (selection is reader-owned).",
    )
    runtime: str = Field(
        "local",
        description=(
            "Which scheduler wakes a role binary for a ready bead, by registered name: claude "
            "(today's Task-tool sub-agent fanout — documented, not a bh-owned implementation; "
            "harness-bound, cannot be the default) | local (poll loop + subprocess supervision, "
            "harness-agnostic default) | temporal (Temporal workers, fleet-scale) | any name a "
            "plugin registered with `beadhive.runtime.register_runtime`. Validated against that "
            "registry when the config loads; an unregistered name is rejected. See "
            "docs/WORK.md#runtime-tiers, docs/design/work-runtime-tiers-adr.md and "
            "docs/design/gas-city-runtime-seam-adr.md. The published contract schema keeps the "
            "built-in names as its `enum` (a closed enum cannot be removed within an official "
            "contract major); names plugins register are validated by the registry at load."
        ),
        # Same-major compatibility (contract_release `closed-union members changed`): dropping
        # the enum is a major-cut decision, so the published schema still lists the built-ins
        # while the model accepts any well-formed name. NOTE: the `description` above is part of
        # the published artifact and still describes the pre-bh-igvro behaviour (registry
        # validated at load); rewording it needs a contract-release regeneration, so it is left
        # for the operator's call.
        json_schema_extra={"enum": ["claude", "local", "temporal"]},
    )
    landing: Literal["local", "pr"] = Field(
        "local",
        description=(
            "How merge/finish land on the shared integration branch: local (--no-ff merge) | "
            "pr (push + `gh pr create`; gh:pr gate + `bh work land` complete the close)."
        ),
    )
    push_remote: str = Field(
        "origin", description="Remote branch pushes target (submit gh:* publish + landing: pr)."
    )
    state_push: Literal["sync", "background"] = Field(
        "sync",
        description=(
            "Where assign/submit run their best-effort bead-state push: sync (inline, the "
            "verb waits) | background (a detached child that coalesces with other pushes for "
            "the same store and logs to <bh home>/logs/state-push.log). The push's "
            "pre-transfer `dolt fsck` scans the whole store, so on a large store it is minutes "
            "of CPU per verb."
        ),
    )
    state_pull: Literal["auto", "always"] = Field(
        "auto",
        description=(
            "Whether claim/resume/next may skip their bead-state pull: auto (skip only when the "
            "hive is single-writer, this host is proven its current writer and a pull has "
            "succeeded since it became that) | always (pull every time). The pull is a refresh, "
            "not a lock."
        ),
    )
    state_pull_hq_timeout: float = Field(
        5.0,
        gt=0,
        description=(
            "Total seconds work.state_pull: auto may wait for HQ to show the hive's lease; "
            "past it the claim pulls."
        ),
    )
    integration_branch: str = Field(
        "main", description="Base the bead branch merges back to / is measured against."
    )
    integration: WorkIntegrationConfig = Field(
        default_factory=WorkIntegrationConfig,
        description=(
            "Integration mode (trust-profiles ADR, amendment 2026-12-05): local | shared, "
            "honoured only under the open write policy."
        ),
    )
    max_commits: int = Field(
        10, description="submit rejects a branch with more commits than this over the base."
    )
    enforce_signing: bool = Field(
        False,
        description=(
            "When true, merge refuses a branch unless EVERY commit in the merge range carries a "
            "signature git verifies as TRUSTED (`git log --format=%G?` = G), names the offending "
            "commits, and does not merge. No grandfathering: commits made before the flag was "
            "turned on are refused like any other — re-sign them (rebase) or leave the flag off. "
            "Default false because turning it on for an unprepared fleet would block every "
            "merge. Verification needs `gpg.ssh.allowedsignersfile` pointing at a real file — bh "
            "keeps one in the HQ store and `bh host identity` enrolls this host + wires it up. "
            "WITHOUT a usable one git reports even a perfectly-signed commit as N (key unset) "
            "or U (file missing) and never G — measured, git 2.54 — so the gate refuses "
            "everything until that file is real."
        ),
    )
    precious_globs: list[str] = Field(
        default_factory=lambda: list(DEFAULT_PRECIOUS_GLOBS),
        description=(
            "Local-only paths protected regardless of size, matched against what git lists "
            "(a file, or a whole ignored folder), never inside a folder: see precious_names "
            "(per-hive replaces global)."
        ),
    )
    junk_globs: list[str] = Field(
        default_factory=lambda: list(DEFAULT_JUNK_GLOBS),
        description=(
            "Disposable paths excluded before stat/walk (per-hive replaces global); bd's live "
            "and rotated backup stores remain excluded regardless of overrides."
        ),
    )
    precious_min_bytes: int = Field(
        DEFAULT_PRECIOUS_MIN_BYTES,
        ge=0,
        description="Review threshold in bytes for ignored/untracked paths outside the taxonomy.",
    )
    precious_names: list[str] = Field(
        default_factory=lambda: list(DEFAULT_PRECIOUS_NAMES),
        description=(
            "File names that hold a worktree wherever they are among its ignored files, junk "
            "folders included, matched without regard to case; installed packages do not count "
            "(per-hive replaces global)."
        ),
    )
    batch_max_size: int = Field(
        5, description="Max issues a planner-declared batch:<group> may hold as one unit."
    )
    ledger_ttl: str = Field(
        "P1D",
        description=(
            "How long a recorded validation verdict stays reusable, as an ISO-8601 duration "
            "(PT30M | PT4H | P1D). The verdict ledger keys on (tree hash, validate-cmd hash), so "
            "an aging entry is a claim about bytes that are still identical but were last proved "
            "green a while ago. Default P1D — exactly the 24h shipped since bh-dfx0. The "
            "realistic reuse window is minutes-to-hours: tune this DOWN, not up."
        ),
    )

    @field_validator("runtime")
    @classmethod
    def _registered_runtime(cls, v):
        """`work.runtime` must be a well-formed runtime name — SYNTAX only at load
        (gas-city-runtime-seam-adr.md Decision 1). Whether a package provides it is checked
        where the value is used, so one hive's choice cannot break config load on a host that
        lacks the package."""
        return check_runtime_name_syntax(v)

    @field_validator("validate_subset")
    @classmethod
    def _subset_placeholder(cls, v):
        """A template bh cannot fill is not a template. Loud here (and at `bh config set`); the
        READ path (`converge.template`) degrades to absent instead, so tier 2 fails open to the
        full run rather than failing a validation on a typo."""
        if v and SUBSET_PLACEHOLDER not in v:
            raise ValueError(
                f"work.validate_subset must contain the {SUBSET_PLACEHOLDER} placeholder "
                f"(where the failing test names go): {v!r}"
            )
        return v

    @field_validator("validation_trust")
    @classmethod
    def _trust_entry_names(cls, v):
        for name in v:
            _refuse_token_shape("work.validation_trust.<name> (an entry name)", name)
        if any(not _REMOTE_NAME.fullmatch(name) for name in v):
            raise ValueError(
                f"work.validation_trust entry names must be routing entry names ({_NAME_RULE})"
            )
        return v

    @field_validator("validation_artifact_root")
    @classmethod
    def _artifact_root_is_absolute(cls, v):
        if v and not Path(v).expanduser().is_absolute():
            raise ValueError("validation_artifact_root must be an absolute path")
        return v

    @field_validator("ledger_ttl")
    @classmethod
    def _iso8601_duration(cls, v):
        """Catch a typo here, where it is one loud error at validation time. `config.ledger_ttl`
        deliberately degrades to the default instead, so a hand-edited bad value can never fail
        an unrelated `bh` command.

        A NEGATIVE duration (`-P1D`) is a well-formed ISO-8601 duration that pydantic's own
        `timedelta` adapter happily parses (bh-ku9n9.19, item 3) — but `config.duration_seconds`
        would then hand the ledger a negative TTL, which makes `_is_fresh` false for every entry.
        Fail-safe (nothing is ever wrongly reused), but silent: the operator gets zero reuse and
        no signal why. Reject it here, loudly, instead."""
        try:
            parsed = _TIMEDELTA.validate_python(v)
        except ValidationError as exc:
            raise ValueError(f"not an ISO-8601 duration (want PT30M / PT4H / P1D): {v!r}") from exc
        if parsed.total_seconds() < 0:
            raise ValueError(f"ledger_ttl must not be negative (want PT30M / PT4H / P1D): {v!r}")
        return v

    attest: AttestConfig = Field(
        default_factory=AttestConfig,
        description=(
            "Attest key catalog + impact resolver (Attested Green ADR, Amendment 1). Absent is "
            "today's whole-tree gate: no keys, native-full."
        ),
    )
    gate: GateConfig = Field(
        default_factory=GateConfig,
        description=(
            "Gate-model settings (attest-keys ADR): high-water carry discovery and the opt-in "
            "push-hook acceptance."
        ),
    )
    dispatch: DispatchConfig = Field(default_factory=DispatchConfig)
    beads: BeadsConfig = Field(default_factory=BeadsConfig)
    identity: IdentityConfig | None = Field(
        None,
        description="Agent identity profile; omit (or mode: supervised) to inherit git config.",
    )
    conflict: ConflictConfig = Field(default_factory=ConflictConfig)


# ---- hq (Factory HQ remote, bh-e0y8.1) ----------------------------------------


class HqFnoxRef(_Section):
    """Host-local fnox lookup; the value itself is never configuration."""

    config_path: str = ""
    profile: str = ""
    key: str = ""

    @model_validator(mode="after")
    def valid_ref(self):
        if self.config_path and not Path(self.config_path).is_absolute():
            raise ValueError("fnox config path must be absolute")
        if self.profile and not re.fullmatch(r"[A-Za-z0-9_-]+", self.profile):
            raise ValueError("invalid fnox profile")
        if self.key and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.key):
            raise ValueError("invalid fnox key")
        return self


class HqSqlConnection(_Section):
    """One scoped SQL principal with an explicit host-local transport policy."""

    host: str = ""
    port: int = Field(3308, ge=1, le=65535, strict=True)
    database: str = ""
    user: str = ""
    tls_mode: Literal["required", "disabled"] = "required"
    server_name: str = ""
    ca_file: str = ""
    credential: HqFnoxRef = Field(default_factory=HqFnoxRef)
    connect_timeout: int = Field(5, ge=1, le=30, strict=True)
    read_timeout: int = Field(5, ge=1, le=30, strict=True)
    write_timeout: int = Field(5, ge=1, le=30, strict=True)
    operation_timeout: int = Field(15, ge=1, le=60, strict=True)

    @model_validator(mode="after")
    def valid_binding(self):
        if self.host and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", self.host):
            raise ValueError("invalid SQL endpoint hostname")
        if self.database and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", self.database):
            raise ValueError("invalid SQL database identifier")
        if self.user and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,31}", self.user):
            raise ValueError("invalid SQL principal name")
        if self.ca_file and not Path(self.ca_file).is_absolute():
            raise ValueError("SQL CA path must be absolute")
        if self.server_name and self.server_name != self.host:
            raise ValueError("SQL server name must match endpoint hostname")
        return self


class HqSqlConfig(_Section):
    """Dedicated config service and optional, separately credentialed runtime."""

    enabled: StrictBool = False
    reader: HqSqlConnection = Field(default_factory=HqSqlConnection)
    publisher: HqSqlConnection | None = None
    runtime: HqSqlConnection | None = None
    observer: HqSqlConnection | None = None
    authority_writer: HqSqlConnection | None = None
    runtime_backend_identity: str = ""
    runtime_generation: str = ""
    runtime_initial_revision: str = ""
    runtime_floor_path: str = ""
    runtime_operator_public_key: str = ""
    cache_ttl: int = Field(30, ge=1, le=300, strict=True)
    floor_path: str = ""
    backend_identity: str = ""
    generation: str = ""
    minimum_sequence: int = Field(1, ge=1, strict=True)
    initial_revision: str = ""
    liveness: Literal["receiver", "signed"] = Field(
        "receiver",
        description=(
            "Frame liveness source for this HOST. `receiver` (default) trusts the "
            "SqlTrustedReceiver's public observation and renews the hive lease through it. "
            "`signed` verifies this frame's newest signed heartbeat from its own inbox at "
            "read time, treats hive-lease expiry as an advisory failover hint, and makes no "
            "receiver round trip on the dev path. Adopt, release and failover still need a "
            "receiver. BH_HQ_SQL_LIVENESS, when set, overrides this value."
        ),
    )

    @model_validator(mode="after")
    def valid_bootstrap(self):
        if self.runtime is not None and (
            self.observer is not None or self.authority_writer is not None
        ):
            raise ValueError("frame runtime binding cannot carry observer/operator credentials")
        if self.floor_path and not Path(self.floor_path).is_absolute():
            raise ValueError("SQL floor path must be absolute")
        if self.enabled and not all(
            (
                self.reader.host,
                self.reader.database,
                self.reader.user,
                self.reader.tls_mode == "disabled"
                or (self.reader.ca_file and self.reader.server_name),
                self.reader.credential.config_path,
                self.reader.credential.profile,
                self.reader.credential.key,
                self.floor_path,
                self.backend_identity,
                self.generation,
                self.initial_revision,
            )
        ):
            raise ValueError("enabled SQL bootstrap requires explicit trust and reader binding")
        if self.initial_revision and not re.fullmatch(r"[0-9a-v]{32}", self.initial_revision):
            raise ValueError("invalid initial Dolt revision")
        if self.runtime is not None and not all(
            (
                self.runtime.host,
                self.runtime.database,
                self.runtime.user,
                self.runtime.tls_mode == "disabled"
                or (self.runtime.ca_file and self.runtime.server_name),
                self.runtime.credential.config_path,
                self.runtime.credential.profile,
                self.runtime.credential.key,
                self.runtime_backend_identity,
                self.runtime_generation,
                self.runtime_initial_revision,
                self.runtime_floor_path,
                self.runtime_operator_public_key,
            )
        ):
            raise ValueError("runtime binding requires separate explicit authority trust")
        if self.runtime_initial_revision and not re.fullmatch(
            r"[0-9a-v]{32}", self.runtime_initial_revision
        ):
            raise ValueError("invalid initial runtime Dolt revision")
        if self.runtime_floor_path and not Path(self.runtime_floor_path).is_absolute():
            raise ValueError("runtime floor path must be absolute")
        if self.runtime_operator_public_key and not self.runtime_operator_public_key.startswith(
            "ssh-ed25519 "
        ):
            raise ValueError("runtime operator key must be an Ed25519 public key")
        return self


class HqReleaseCatalogConfig(_Section):
    """Signed release catalog automation (``hq.release_catalog``, bh-vfrem.4). HOST-local: it
    names the host whose daemon runs the importer. The catalog credential itself is
    ``hq.sql.release_catalog`` in the operator settings file, never in host.yaml."""

    auto_import: StrictBool = Field(
        False,
        description=(
            "Run a host-daemon timer that imports each new PyPI release into the signed release "
            "catalog (`bh hq release-catalog import`, same verification, INSERT-only "
            "credential). Off by default. Needs dolt-server HQ, the catalog writer settings file "
            "and `beadhive[release-verify]`; it never imports an older or pre-release version, "
            "and does nothing until the first entry has been imported by hand."
        ),
    )
    interval_seconds: float = Field(
        3600.0,
        gt=0,
        le=86_400,
        description="Seconds between PyPI listings while auto_import is on.",
    )
    backfill: StrictBool = Field(
        False,
        description=(
            "With auto_import on, also re-import catalogued, unrevoked versions from 0.44.0 on "
            "that lack their per-artifact rows (bh-crgwa7), oldest first. Off by default. "
            "Re-importing is idempotent and never blocks a newer release."
        ),
    )
    backfill_max_versions: int = Field(
        1,
        ge=1,
        le=50,
        description="Most versions the backfill re-imports per auto-import tick.",
    )
    operator_settings: str = Field(
        "",
        description=(
            "Absolute path of the operator settings file carrying hq.sql.release_catalog. When "
            "empty, BH_HQ_OPERATOR_SETTINGS in the daemon's environment is used."
        ),
    )
    trusted_root: str = Field(
        "",
        description=(
            "Absolute path of a pinned Sigstore trusted_root.json for offline verification. "
            "When empty the TUF root is refreshed online."
        ),
    )

    @model_validator(mode="after")
    def _absolute_paths(self):
        for name in ("operator_settings", "trusted_root"):
            value = getattr(self, name)
            if value and not Path(value).is_absolute():
                raise ValueError(f"release_catalog {name} must be an absolute path")
        return self


class HqApiConfig(_Section):
    """Where this host reaches the HQ service (``hq.api``, bh-g76hp). Used only when
    ``hq.route`` is ``api``. HOST-local. The caller's identity is the credential the Gateway
    ``hq`` plane authenticates (a client certificate on its TLS listener, or the auth proxy
    in front of its socket), never a value carried in a request."""

    url: str = Field(
        "",
        description=(
            "Base URL of the Gateway hq plane, for example `https://hq.example.org:8443`. "
            "Over `unix_socket` it is only the request authority (default `http://hq`)."
        ),
    )
    unix_socket: str = Field(
        "",
        description=(
            "Absolute path of the Gateway hq plane's proxy socket. When set, requests go over "
            "it instead of the network."
        ),
    )
    client_cert: str = Field(
        "", description="Absolute path of this frame's mTLS client certificate (PEM)."
    )
    client_key: str = Field(
        "", description="Absolute path of the private key for `client_cert` (PEM)."
    )
    ca_cert: str = Field(
        "", description="Absolute path of the CA bundle that verifies the Gateway (PEM)."
    )
    operator_cert: str = Field(
        "",
        description=(
            "Absolute path of the HQ operator's mTLS client certificate (PEM), bound as the "
            "Gateway `operator` kind. Opt-in: when set, only operator-scoped calls present it "
            "(`POST /incarnations` and the plan/apply of rebind, release-policy, manifest "
            "publication and release-catalog import/revoke); every other call keeps "
            "`client_cert`. Unset, operator calls present `client_cert` as before. Needs `url` "
            "(a `unix_socket` presents no client certificate)."
        ),
    )
    operator_key: str = Field(
        "", description="Absolute path of the private key for `operator_cert` (PEM)."
    )
    operator_public_key: str = Field(
        "",
        description=(
            "OpenSSH Ed25519 public key of the HQ operator. Authority, config and eligibility "
            "responses are verified against it (`signed` authority mode); unset, they are "
            "refused in that mode."
        ),
    )
    floor_path: str = Field(
        "",
        description=(
            "Absolute path of this host's durable restore floor for api reads. Unset, "
            "authority-bearing reads are refused (nothing is verified without a floor)."
        ),
    )
    initial_revision: str = Field(
        "", description="Head the restore floor starts at when no floor file exists yet."
    )
    backend_identity: str = Field("", description="Pinned HQ backend identity (optional).")
    generation: str = Field("", description="Pinned HQ authority generation (optional).")

    @model_validator(mode="after")
    def _absolute_paths(self):
        if self.operator_public_key and not self.operator_public_key.startswith("ssh-ed25519 "):
            raise ValueError("hq.api operator_public_key must be an Ed25519 public key")
        for name in (
            "unix_socket",
            "client_cert",
            "client_key",
            "ca_cert",
            "operator_cert",
            "operator_key",
            "floor_path",
        ):
            value = getattr(self, name)
            if value and not Path(value).is_absolute():
                raise ValueError(f"hq.api {name} must be an absolute path")
        if bool(self.client_cert) != bool(self.client_key):
            raise ValueError("hq.api client_cert and client_key are set together")
        if bool(self.operator_cert) != bool(self.operator_key):
            raise ValueError("hq.api operator_cert and operator_key are set together")
        return self


class HqSyncConfig(_Section):
    """``hq.sync`` (bh-8fdm2h): the host daemon publishes HQ's Beads state on a timer, like
    ``hive.sync.auto_push`` does for a hive. Effective on the host that holds HQ's store (the
    factory); a host with no local HQ store does nothing."""

    enabled: StrictBool = Field(
        False,
        description=(
            "Run HQ's Beads publish from the host daemon: the loop pushes HQ's store every "
            "`interval` while anything is pending, under the per-store push lock, backing off "
            "within `retry_backoff` after a failure and leaving the flush-pending marker "
            "(`bh doctor`, `bh hive ready`) until a push lands. Off by default; the daemon "
            "must be running, and restarted if nothing had hive.sync or hq.sync on when it "
            "started. `bh hq push` stays as the explicit flush."
        ),
    )
    interval: str = Field(
        "10m",
        description="Timer between HQ publishes while anything is pending (`30s`/`10m`/`2h` "
        "or ISO-8601; must be positive).",
    )
    retry_backoff: str = Field(
        "30s..10m",
        description="Exponential backoff `<first>..<cap>` after a failed HQ publish.",
    )

    @field_validator("interval")
    @classmethod
    def _interval(cls, v):
        return _sync_duration(v)

    @field_validator("retry_backoff")
    @classmethod
    def _backoff(cls, v):
        return _sync_backoff(v)


class HqConfig(_Section):
    """Factory HQ remote (``hq``) — where the factory's central HQ store publishes to."""

    mode: Literal["git", "dolt-server", "api"] = Field(
        "git",
        description=(
            "HQ backend: `git` (default), `dolt-server` (the HQ SQL server) or `api` (a HOST "
            "bootstrap that reaches HQ only through the hq-service, the same as `hq.route: "
            "api`; it needs `hq.api` and carries no `hq.sql`)."
        ),
    )
    path: str | None = Field(
        None,
        description=(
            "HOST-only location of the HQ checkout. Precedence: $BH_HQ (legacy $WS_HQ) > "
            "`hq.path` > <BH_HOME>/hq. HQ-adjacent state (HQ backups, fleet authority state, "
            "beadyard adoption journals) lives beside the resolved HQ directory."
        ),
    )
    beadyard_id: str | None = Field(
        None,
        description=(
            "HOST-local pin copied from canonical HQ beadyard.json at explicit frame bootstrap; "
            "never generated by config reads or stored as a second SQL column."
        ),
    )

    @field_validator("beadyard_id")
    @classmethod
    def _canonical_beadyard_id(cls, value):
        if value is not None:
            from .domain.beadyard_identity import parse_id

            return parse_id(value)
        return value

    authority_anchor: str = ""
    admission_policy: Literal["manual", "open"] | None = Field(
        None,
        description=(
            "FLEET override of the trust profile's admission knob: `open` (registration alone "
            "admits) or `manual` (an operator grant admits; under `attested` the grant still "
            "needs three fresh heartbeats). Unset (default) follows hq.trust_profile: `open` "
            "for the open profile, otherwise `manual` (the trusted profile admits through "
            "`bh hq authority join`). Like a per-knob override it may only require more trust "
            "than the profile unless the operator key signs it; a loosening value is refused "
            "and the profile's rule stays."
        ),
    )
    authority_mode: Literal["signed", "trusted", "inherit"] = Field(
        "inherit",
        description=(
            "Frame-local HQ authority mode (HOST only, never fleet). `signed` verifies "
            "authority, heartbeat and config signatures; `trusted` is an opt-in waiver; "
            "`inherit` (default) follows the fleet default, which resolves to `signed` until "
            "one is set. BH_HQ_AUTHORITY_MODE, when set, overrides this value."
        ),
    )
    authority_expiry_recheck_s: float = Field(
        300.0,
        ge=0,
        description=(
            "HOST-only. Seconds a command reuses its last read of the HQ authority status for "
            "the expiry warning (default 300). `0` re-reads on every command. The first read "
            "of a process uses the default; the value is learned from the host config that "
            "read loads anyway."
        ),
    )
    default_authority_mode: Literal["signed", "trusted"] = Field(
        "signed",
        description=(
            "FLEET default HQ authority mode for frames whose hq.authority_mode is `inherit` "
            "(the default). Set it with `bh hq authority mode-signed|mode-trusted`, never by "
            "hand: raising it to `trusted` takes effect on a signed frame only once the "
            "operator re-signs authority against the new config head (SQL) or signs the "
            "config commit (Git); lowering it to `signed` always takes effect. A trusted "
            "fleet also admits a registering frame without an operator grant (open "
            "admission). Upgrade every frame to 0.24.0 before setting it: 0.23.x rejects the "
            "key."
        ),
    )
    route: Literal["sql", "api"] = Field(
        "sql",
        description=(
            "HOST-only. Which adapter this host's HQ calls use: `sql` (default; this host "
            "opens the HQ SQL server itself) or `api` (the hq-service, through the Gateway hq "
            "plane named by `hq.api`). There is no fallback between them: an `api` host whose "
            "service is down fails, and switching back is this one setting."
        ),
    )
    session_via_port: bool = Field(
        False,
        description=(
            "HOST-only, `hq.route: sql` hosts only. Route this frame's session renew and "
            "conformance-evidence post through the HQ port (the SQL adapter) instead of the "
            "direct SQL session calls. Off (default) keeps the direct SQL path unchanged. An "
            "`hq.route: api` host ignores it: it always renews and posts evidence through "
            "hq-service. `BH_HQ_SESSION_VIA_PORT` (`1`/`true`) overrides it for one process. A "
            "port renew that cannot be sent is a failed renewal, never a silent SQL fallback."
        ),
    )
    session_dual_write: bool = Field(
        False,
        description=(
            "HOST-only. Retired (bh-65s71): accepted and ignored. An `hq.route: api` host "
            "reads and writes no SQL frame runtime, so hq-service is the only writer of its "
            "session and evidence; a SQL dual write waits on bh-ubpoc. "
            "`BH_HQ_SESSION_DUAL_WRITE` is ignored too."
        ),
    )
    service_host: bool = Field(
        False,
        description=(
            "HOST-only. Marks this host as the hq-service host (bh-d9anb), the only host that "
            "may open HQ SQL directly (the SQL openers, placement, `hq migrate`, `bh hq "
            "authority prune-inbox`). Off (default): every SQL opener on this host is guarded "
            "per `hq.sql_guard`. Nothing infers it. `BH_HQ_SERVICE_HOST` (`1`/`true`) overrides "
            "it for one process."
        ),
    )
    sql_guard: Literal["warn", "refuse", "off"] | None = Field(
        None,
        description=(
            "HOST-only. What a host not marked `hq.service_host` gets when something opens HQ "
            "SQL: `warn` writes one stderr line per process and call site, naming the opener "
            "and caller, and changes no exit code or output; `refuse` raises before "
            "connecting; `off` is silent. Unset (default, 0.40.0): an `hq.route: api` host "
            "warns and an `hq.route: sql` host is untouched and silent; a later release makes "
            "`warn` plus refuse the default. The guard never selects a route and never falls back. "
            "`BH_HQ_SQL_GUARD` overrides it for one process."
        ),
    )
    trust_profile: Literal["open", "trusted", "verified", "attested"] = Field(
        "verified",
        description=(
            "FLEET trust profile (trust-profiles ADR section 2): sets authority, admission, "
            "placement, off-primary write policy and tenure together, plus a capability "
            "ceiling. `verified` (default) is 0.24.0's behaviour. Publish it with `bh hq "
            "authority profile-<name> --confirm`, never by hand: raising it towards `open` "
            "needs the operator key once, lowering it always takes effect. Its authority "
            "column is hq.default_authority_mode unless that is set explicitly."
        ),
    )
    placement_mode: Literal["director", "self"] | None = Field(
        None,
        description=(
            "HOST override of the trust profile's placement knob: `director` (director CAS "
            "only) or `self` (self-place on a hive with no live writer session). Unsigned, so "
            "it may only require more trust than the profile; a loosening value is refused "
            "and the profile's value stays."
        ),
    )
    tenure: float | None = Field(
        None,
        gt=0,
        allow_inf_nan=False,
        description=(
            "HOST override of the trust profile's tenure knob, in seconds: under `open` the "
            "tenure ceiling (default 24 h; it may only shorten it), otherwise an extra bound "
            "below the hive's failover_after / heartbeat TTL."
        ),
    )
    tenure_refresh: float | None = Field(
        None,
        gt=0,
        allow_inf_nan=False,
        description=(
            "HOST: seconds between the host daemon's refreshes of the elected-tenure cache "
            "(verified HQ config snapshot and per-capability decisions). Unset: a quarter of "
            "the shorter of failover_after and the tenure. Never longer than the tenure; "
            "revocation latency equals it outside `attested`."
        ),
    )
    tenure_cache: StrictBool | None = Field(
        None,
        description=(
            "HOST: whether commands read the verified HQ config snapshot and their `author` / "
            "`claim` decisions from the elected-tenure cache the host daemon refreshes (SQL "
            "route only; an `hq.route: api` host never uses it). Unset (default): on once this "
            "host has learned an explicit hq.trust_profile, off otherwise, so a fleet with no "
            "profile keeps one HQ read per command. `false` (or BH_HQ_TENURE_CACHE=off) "
            "turns it off; `true` turns it on without a profile."
        ),
    )
    api: HqApiConfig = Field(default_factory=HqApiConfig)
    sql: HqSqlConfig = Field(default_factory=HqSqlConfig)
    release_catalog: HqReleaseCatalogConfig = Field(default_factory=HqReleaseCatalogConfig)
    sync: HqSyncConfig = Field(
        default_factory=HqSyncConfig,
        description="The host daemon's timed publish of HQ's Beads state (bh-8fdm2h).",
    )

    remote: str = Field(
        "",
        description=(
            "HQ repo remote: `<owner>/beadhive-hq`, an absolute local path, "
            "or local `file://` URL. "
            "Empty (default) derives `<owner>` "
            "from the logged-in `gh` identity at read time (`config.hq_remote`) — host "
            "identity, so the answer does not vary by which hive you invoke from; an "
            "explicit value here always overrides the derivation. `bh hq init`/`clone` "
            "confirm the result interactively unless `--auto` is passed."
        ),
    )

    @model_validator(mode="after")
    def _api_route_binding(self):
        """``hq.route: api`` (or ``hq.mode: api``) needs the service endpoint in ``hq.api``;
        ``hq.sql`` is optional there and never consulted for HQ calls (bh-e437a)."""
        explicit_route = "route" in self.model_fields_set
        if self.mode == "api" and explicit_route and self.route != "api":
            raise ValueError("hq.mode api needs hq.route api (or no hq.route)")
        api_route = self.route == "api" if explicit_route else self.mode == "api"
        if api_route and not (self.api.url or self.api.unix_socket):
            raise ValueError("hq.route api needs hq.api.url or hq.api.unix_socket")
        return self


# ---- host (multi-host primary / host lease, bh-ytbb.6) ------------------------


class HostLeaseConfig(_Section):
    """**Host-lease** timing (``host.lease``) — the TTL/renewal contract behind
    ``refs/bh/lease/<prefix>`` in HQ (``docs/design/multi-host-model-adr.md``, Amendment 1
    §3; implemented in :mod:`beadhive.host_lease`).

    "Host lease" is host ↔ hive, deliberately distinct from ``bd``'s *worker* lease
    (worker ↔ issue: ``lease_expires_at``, ``bd heartbeat`` / ``bd reclaim``) — Amendment 1
    §5. Nothing here configures bd's.

    Both keys are **fleet-scoped** (``config_partition.FLEET_PREFIXES``) on purpose: expiry is
    a shared judgement. If two hosts disagreed about when a lease lapses, one would consider a
    hive free while the other still considered itself primary — the exact split-brain the
    fence exists to prevent. Per-host variation is expressed through the host's ``role``
    (``hosts/<host_id>.yaml``), which SCALES this baseline
    (:func:`beadhive.host_lease.ttl_for_role`) — never by per-host overrides of these keys.
    """

    evict_after_s: float = Field(900.0, gt=0, allow_inf_nan=False)

    renew_interval: float = Field(
        300.0,
        description=(
            "Seconds between host-lease renewals while a dispatcher has active workers (no "
            "daemon, no cron). ADR Amendment 1 §3 default: 300 (5 min). Must stay comfortably "
            "below `host.lease.ttl`."
        ),
    )
    ttl: float = Field(
        1800.0,
        description=(
            "Seconds a host lease stays valid without renewal; past it another host may take "
            "the hive. ADR Amendment 1 §3 default: 1800 (30 min) — the `transient` "
            "baseline. An `executor` host scales it up for long stable tenure; "
            "a `viewer` never adopts at all."
        ),
    )


class HostDispatchConfig(_Section):
    """Unattended-dispatch supervision (``host.dispatch``, bh-e7r9q.4/.5) — the backend
    selection for ``bh host dispatch run --hive <hive>`` and the dumb picker it drives.

    Per-HOST, not fleet-scoped like ``host.lease``: which supervisor exists (systemd vs
    launchd vs a container's own restart policy) is a fact about THIS machine, not a shared
    fleet judgement."""

    enabled: bool = Field(True, description="Allow frame intake; legacy hosts retain lease policy.")

    backend: str = Field(
        "systemd",
        description=(
            "Dispatch supervision: 'systemd' installs and persists per-hive systemd --user "
            "units (the default). 'process' runs bh host dispatch run in the foreground "
            "under an external supervisor, which owns restart and status. 'container' and "
            "'launchd' select that same process runtime; they do not install services. "
            "Stop the foreground process with SIGTERM for bounded draining."
        ),
    )
    max_epics_in_flight: int = Field(
        3,
        description=(
            "How many `bh work loop <epic>` child processes the hive-level picker "
            "(`bh host dispatch run`) runs at once. Deliberately dumb: kicked-off epics in "
            "`bd ready` order, bounded by this cap — NO cross-hive arbitration, NO budget "
            "reasoning (both belong to the director loop at the second-hive trigger, "
            "operator decision 2026-08-10). This is NOT the per-epic seat concurrency cap "
            "(`work.dispatch.max_concurrency`), which bounds seats WITHIN one epic's loop."
        ),
    )
    poll_interval: float = Field(
        10.0,
        description=(
            "Seconds the hive-level picker sleeps between passes: lease check, reap finished "
            "`bh work loop` children, pick the next kicked-off ready epic if there is room."
        ),
    )
    stale_after_seconds: float = Field(
        900.0,
        description=(
            "`bh doctor`'s dispatch section (bh-e7r9q.6) flags a RUNNING loop as stalled when "
            "no pass has been recorded in this many seconds (default 900 = 15 min — well over "
            "the default `poll_interval`, so this is a genuine stall signal, not poll jitter)."
        ),
    )


class HostForwardServeConfig(_Section):
    """This frame's hive server takes forwarders (``host.forward.serve``, bh-g7dlo; ADR §3
    condition 16). Opt-in per frame: off, ``bh doctor`` reports nothing about forwarding here.
    The forwarder-session kill before a divert reset runs whatever ``enabled`` says (it only
    ever kills non-operator logins), unless ``quiesce_before_reset`` is false."""

    enabled: StrictBool = Field(
        False,
        description=(
            "This frame serves forwarders: `bh doctor` reports the globals watchdog list, the "
            "read-only DOLT_ROOT_PATH and forwarder grant conformance for its server-mode hives."
        ),
    )
    operators: list[str] = Field(
        default_factory=lambda: ["root", "watchdog"],
        description=(
            "Logins on the hive server that are NOT forwarders (bd's own, the watchdog's). Every "
            "other account must hold the table-scoped forwarder shape; their sessions are killed "
            "before a divert reset. Dolt's built-in accounts are always operators."
        ),
    )
    require_tls: StrictBool = Field(
        True, description="Forwarder accounts are created, and must stay, REQUIRE SSL."
    )
    quiesce_before_reset: StrictBool = Field(
        True,
        description=(
            "Kill every forwarder session before a demoted primary's DOLT_RESET --hard, so an "
            "in-flight forwarded write is refused rather than acknowledged and dropped (M13 E5). "
            "BH_FORWARD_QUIESCE=off also disables it."
        ),
    )
    watched: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Overrides or additions to the watched globals (default: dolt_force_transaction_"
            "commit=0, dolt_transaction_commit=0, read_only=0, max_connections=100)."
        ),
    )
    unwatched: list[str] = Field(
        default_factory=list, description="Watched globals to drop (a deliberate policy choice)."
    )
    root_path: str = Field(
        "",
        description=(
            "The hive server's DOLT_ROOT_PATH, checked read-only by `bh doctor` (empty: reported "
            "as not checked)."
        ),
    )

    @model_validator(mode="after")
    def valid_serve(self):
        if self.root_path and not Path(self.root_path).is_absolute():
            raise ValueError("forward serve root_path must be absolute")
        for name in (*self.watched, *self.unwatched):
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name):
                raise ValueError(f"invalid watched global name {name!r}")
        for login in self.operators:
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}", login):
                raise ValueError(f"invalid operator login {login!r}")
        return self


class HostForwardConfig(_Section):
    """The forward write path, option A (``host.forward``, bh-g7dlo; ADR §3, condition 16).

    Opt-in per frame. With ``enabled``, `bh hive forward point <hive>` points this frame's bd for
    a hive at the current primary's hive server (``endpoints[<primary frame>]``) with this frame's
    own host-pinned TLS login, re-points it when placement moves, and refuses (fails closed) when
    the placed primary is not the writer."""

    enabled: StrictBool = Field(
        False,
        description="This frame forwards bd writes (claim, create, close) to the hive's primary.",
    )
    endpoints: dict[str, HqSqlConnection] = Field(
        default_factory=dict,
        description=(
            "Primary frame id -> its hive server binding (host, port, database, this frame's "
            "user, tls_mode, server_name, ca_file, fnox credential)."
        ),
    )
    serve: HostForwardServeConfig = Field(default_factory=HostForwardServeConfig)

    @model_validator(mode="after")
    def valid_endpoints(self):
        for frame, endpoint in self.endpoints.items():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", frame):
                raise ValueError(f"invalid forward endpoint frame id {frame!r}")
            if endpoint.tls_mode == "required" and not (endpoint.ca_file and endpoint.server_name):
                raise ValueError(f"forward endpoint {frame!r} requires ca_file and server_name")
        return self


class FrameBridgeIdentityConfig(_Section):
    """Enrollment-owned identity of the private Factory bridge."""

    host_id: str | None = None
    instance_id: str | None = None
    factory_id: str | None = None
    primary_hive_id: str | None = None


class HostFrameCapabilitiesConfig(_Section):
    """Operator-declared capabilities of this frame (``host.frame.capabilities``), published in
    its host manifest by ``bh host init``. Every field is explicit: nothing is probed or inferred
    (``arch`` alone comes from the running machine)."""

    isolation: Literal["kvm", "microvm", "container", "workstation"] | None = Field(
        None, description="Isolation the frame runs under (required to enroll a frame)."
    )
    trust_zone: Literal["self-hosted", "vendor-hosted"] | None = Field(
        None, description="Trust zone of the frame's substrate (required to enroll a frame)."
    )
    harnesses: list[str] | None = Field(
        None, description="Agent harnesses the frame offers (required to enroll a frame)."
    )
    max_sessions: int | None = Field(
        None, ge=0, description="Concurrent sessions the frame accepts (required to enroll)."
    )


class HostFrameConfig(_Section):
    """Frame-declared manifest inputs (``host.frame``); HOST-only, never fleet-published."""

    capabilities: HostFrameCapabilitiesConfig = Field(default_factory=HostFrameCapabilitiesConfig)


class HostConfig(_Section):
    """Multi-host model policy (``host``) — how this factory arbitrates who may write a hive.

    Distinct from ``hosts/<host_id>.yaml`` (the per-host manifest in HQ,
    :mod:`beadhive.hosts`): that file describes ONE machine; this section is the fleet-wide
    policy every machine applies."""

    frame_id: str = Field(
        "",
        description="Enrollment-owned Fleet identity; config storage does not enroll a host.",
    )
    instance_ref: str = Field(
        "",
        description=(
            "Substrate-owned instance identity of this frame, published in its host manifest "
            "by `bh host init` (`--instance-ref` overrides). Never inferred: a frame without "
            "it cannot be admitted."
        ),
    )
    frame: HostFrameConfig = Field(default_factory=HostFrameConfig)
    frame_bridge: FrameBridgeIdentityConfig = Field(default_factory=FrameBridgeIdentityConfig)
    lease: HostLeaseConfig = Field(default_factory=HostLeaseConfig)
    dispatch: HostDispatchConfig = Field(default_factory=HostDispatchConfig)
    daemon: HostDaemonConfig = Field(
        default_factory=HostDaemonConfig,
        description="Unified host daemon listener, security, transport, and resource limits.",
    )
    forward: HostForwardConfig = Field(
        default_factory=HostForwardConfig,
        description="Forward write path to a hive's primary (opt-in per frame; bh-g7dlo).",
    )


# ---- hive (onboarding policy, bh-m2irb) ----------------------------------------


def _readiness_switch(value):
    """``hive.readiness_warning``: ``on`` / ``off`` as the ADR spells them, or a YAML bool."""
    if isinstance(value, str) and value.strip().lower() in ("on", "off"):
        return value.strip().lower() == "on"
    return value


# ---- hive.sync (batch bead sync, trust-profiles ADR section 5, bh-midl0) ------------------

#: The verbs ``hive.sync.durable_verbs`` must keep. Durability contract (amended 2026-12-14,
#: DECISION bh-8v5mxc): a durable verb returns once its state is committed locally, its work
#: backup is pushed (partitioning ADR condition 18's ordering, unchanged) and a flush is
#: requested; it is published when the pusher's next push lands, which ``--await-sync`` waits
#: for. These two request an immediate flush. The single pusher (``hive.sync.single_pusher``,
#: bh-kptl2v) is opt-in and off by default; while it is off they keep today's best-effort push.
SYNC_REQUIRED_DURABLE_VERBS: tuple[str, ...] = ("submit", "finish")
#: The verbs that consult ``hive.sync.durable_verbs``.
SYNC_DURABLE_VERB_CHOICES: tuple[str, ...] = ("submit", "finish", "close")
#: ``hive.sync.auto_commit`` values, bd's ``dolt.auto-commit`` (``off`` is not offered: a write
#: that is never committed is never pushed).
SYNC_AUTO_COMMIT_CHOICES: tuple[str, ...] = ("on", "batch")

_SHORT_DURATION = re.compile(r"(\d+(?:\.\d+)?)(s|m|h|d)")
_SHORT_UNIT_S = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def sync_duration_seconds(value: Any) -> float:
    """A ``hive.sync`` duration in seconds: ``30s`` / ``5m`` / ``2h`` / ``1d`` as the ADR
    spells them, an ISO-8601 duration (``PT5M``), or a positive number of seconds. Raises
    :class:`ValueError` on anything else, including zero and negative values."""
    if isinstance(value, bool):
        raise ValueError(f"not a duration: {value!r}")
    if isinstance(value, int | float):
        seconds = float(value)
    else:
        text = str(value).strip()
        short = _SHORT_DURATION.fullmatch(text)
        if short is not None:
            seconds = float(short.group(1)) * _SHORT_UNIT_S[short.group(2)]
        else:
            try:
                seconds = _TIMEDELTA.validate_python(text).total_seconds()
            except ValidationError as exc:
                raise ValueError(
                    f"not a duration (want 30s / 5m / 2h / 1d or ISO-8601 PT5M): {value!r}"
                ) from exc
    if not seconds > 0:
        raise ValueError(f"a hive.sync duration must be positive: {value!r}")
    return seconds


def sync_backoff_seconds(value: Any) -> tuple[float, float]:
    """``hive.sync.auto_push.retry_backoff`` (``<first>..<cap>``, e.g. ``30s..10m``) as
    ``(first, cap)`` seconds. Raises :class:`ValueError` unless ``0 < first <= cap``."""
    first, sep, cap = str(value).partition("..")
    if not sep:
        raise ValueError(f"retry_backoff wants <first>..<cap>, e.g. 30s..10m: {value!r}")
    low, high = sync_duration_seconds(first), sync_duration_seconds(cap)
    if low > high:
        raise ValueError(f"retry_backoff's first delay exceeds its cap: {value!r}")
    return low, high


def _sync_auto_commit(value):
    """YAML 1.1 reads a bare ``on`` as ``True``: take it as ``on``."""
    if value is True:
        return "on"
    return value.strip().lower() if isinstance(value, str) else value


def _sync_duration(value):
    if value is not None:
        sync_duration_seconds(value)
    return value


def _sync_backoff(value):
    if value is not None:
        sync_backoff_seconds(value)
    return value


def _sync_durable_verbs(value):
    if value is None:
        return value
    verbs = [str(verb) for verb in value]
    unknown = [verb for verb in verbs if verb not in SYNC_DURABLE_VERB_CHOICES]
    if unknown:
        raise ValueError(
            f"unknown durable verb(s) {unknown}; choose from {list(SYNC_DURABLE_VERB_CHOICES)}"
        )
    missing = [verb for verb in SYNC_REQUIRED_DURABLE_VERBS if verb not in verbs]
    if missing:
        raise ValueError(
            f"durable_verbs must keep {list(SYNC_REQUIRED_DURABLE_VERBS)} (condition 18: "
            f"lifecycle state is never published ahead of its commits); missing {missing}"
        )
    return verbs


class HiveSyncAutoPush(_Section):
    """``hive.sync.auto_push``: the host daemon pushes this host's hive data on a timer."""

    enabled: bool = Field(
        False,
        description="Push this host's hive data from the host daemon, on the timer and after "
        "`max_pending` local commits. The writer pushes main; a replica under the `open` write "
        "policy pushes only refs/dolt/frame/<id>; any other non-writer never pushes.",
    )
    interval: str = Field(
        "5m",
        description="Timer between pushes while anything is pending (`30s`/`5m`/`2h` or "
        "ISO-8601). Default `5m`; left unset on a hive with `hive.sync.single_pusher` on, it is "
        "`10m` (DECISION bh-8v5mxc). PROVISIONAL default until the push-cadence spike "
        "bh-infra-b7at reports.",
    )
    max_pending: int = Field(
        50,
        ge=1,
        description="Push early once this many local commits are pending (a burst does not "
        "wait for the timer).",
    )
    retry_backoff: str = Field(
        "30s..10m",
        description="Exponential backoff `<first>..<cap>` while the remote is unavailable; a "
        "failed background push never blocks a verb.",
    )

    @field_validator("interval")
    @classmethod
    def _interval(cls, v):
        return _sync_duration(v)

    @field_validator("retry_backoff")
    @classmethod
    def _backoff(cls, v):
        return _sync_backoff(v)


class HiveSyncAutoPull(_Section):
    """``hive.sync.auto_pull``: the host daemon pulls on a timer; on the hive's writer under
    the ``open`` write policy it merges the published frame refs instead."""

    enabled: bool = Field(
        False,
        description="Pull on a timer. On the hive's writer under the `open` write policy this "
        "runs the frame-ref merge (never --strategy; a conflicting ref is recorded and held).",
    )
    interval: str = Field(
        "15m",
        description="Timer between pulls (`15m` or ISO-8601). PROVISIONAL default until the "
        "push-cadence spike bh-infra-b7at reports.",
    )

    @field_validator("interval")
    @classmethod
    def _interval(cls, v):
        return _sync_duration(v)


class HiveSyncConfig(_Section):
    """``hive.sync`` (trust-profiles ADR section 5): batch auto-commit and the host daemon's
    periodic auto-push and auto-pull. FLEET default; ``managed_repos[].hive.sync`` overrides it
    per hive. Every switch is off by default, so today's verb-driven sync is unchanged."""

    auto_commit: Literal["on", "batch"] = Field(
        "on",
        description="bd's `dolt.auto-commit` for bh's bd calls: `on` commits every write, "
        "`batch` coalesces local writes until the next flush or durable verb.",
    )
    auto_push: HiveSyncAutoPush = Field(
        default_factory=HiveSyncAutoPush, description="The host daemon's periodic push."
    )
    auto_pull: HiveSyncAutoPull = Field(
        default_factory=HiveSyncAutoPull, description="The host daemon's periodic pull."
    )
    single_pusher: bool = Field(
        False,
        description="Make the host daemon's hive.sync loop the ONE pusher of this hive's store "
        "on this host (bh-kptl2v, opt-in; the daemon must be running, and restarted if no hive "
        "had hive.sync on when it started). Lifecycle verbs (`submit`, `assign`, `finish`, "
        "`close`, `bh hive sync`, the non-writer merge publish) commit locally, push the work "
        "backup as before and return without pushing; `submit`, `finish`, `bh hive sync` and a "
        "durable or `--await-sync` `close` request an immediate flush. `bh report` keeps its "
        "inline push, as does a checkout that is not a registered hive. The loop pushes on "
        "`auto_push.interval` (`10m` when unset), early after `auto_push.max_pending` commits, "
        "and at once for a flush. Explicit flushes wait for the push: `bh hive flush --wait`, "
        "`bh hive sync --push`, `just push` / `just release`, host retire and `bh host lease "
        "release`. Off: verbs push as before.",
    )
    unpublished_after: str | None = Field(
        None,
        description="How long bead state may stay unpublished before every verb prints a "
        "one-line stderr banner `state unpublished since <time> (<last error>)` (`bh doctor` "
        "and `bh hive ready` always show it). Unset: two `auto_push.interval`s. `off` turns "
        "the banner off. The state is read from `<bh home>/logs/state-push.log` and clears "
        "after the next successful push (bh-aagebe).",
    )
    behind_after: str | None = Field(
        None,
        description="How long a store's remote may lag its local head before `bh doctor` and "
        "`bh hive ready` warn `N commits unpushed, last push D days ago` (bh-ilm1ey). Unset: "
        "`1d`. `off` turns the warning off. Age is the store's flush-pending marker, else its "
        "last recorded push in `<bh home>/logs/state-push.log`.",
    )
    behind_commits: int = Field(
        20,
        ge=1,
        description="Unpushed commits at which `bh doctor` and `bh hive ready` warn whatever "
        "the age (bh-ilm1ey). Default 20.",
    )
    behind_fetch: bool = Field(
        False,
        description="Let `bh doctor` and `bh hive ready` pay a network fetch (`bd federation "
        "status`) to count a store's unpushed commits (bh-ilm1ey). Default off: without it only "
        "stores with a pending marker or a failed push are reported, and the commit count is "
        "unknown.",
    )
    durable_verbs: list[str] = Field(
        default_factory=lambda: list(SYNC_REQUIRED_DURABLE_VERBS),
        description="Durable verbs (`submit`, `finish`, `close`); `submit` and `finish` are "
        "required and request an immediate flush. Contract (bh-8v5mxc): a durable verb returns "
        "once its state is committed locally, its work backup is pushed (condition 18 ordering) "
        "and a flush is requested; it is published when the pusher's next push lands, which "
        "`--await-sync` waits for. The pusher is `single_pusher`, opt-in; while it is off these "
        "verbs push as before. Other verbs may pass `--await-sync`.",
    )

    @field_validator("auto_commit", mode="before")
    @classmethod
    def _auto_commit(cls, v):
        return _sync_auto_commit(v)

    @field_validator("unpublished_after")
    @classmethod
    def _unpublished_after(cls, v):
        if v is None or str(v).strip().lower() == "off":
            return v
        return _sync_duration(v)

    @field_validator("behind_after")
    @classmethod
    def _behind_after(cls, v):
        if v is None or str(v).strip().lower() == "off":
            return v
        return _sync_duration(v)

    @field_validator("durable_verbs")
    @classmethod
    def _durable(cls, v):
        return _sync_durable_verbs(v)


class HiveSyncAutoPushOverride(_Section):
    """A hive's own ``auto_push`` keys; an absent key keeps the fleet default."""

    enabled: bool | None = Field(None, description="This hive's `auto_push.enabled`.")
    interval: str | None = Field(None, description="This hive's `auto_push.interval`.")
    max_pending: int | None = Field(None, ge=1, description="This hive's `auto_push.max_pending`.")
    retry_backoff: str | None = Field(None, description="This hive's `auto_push.retry_backoff`.")

    @field_validator("interval")
    @classmethod
    def _interval(cls, v):
        return _sync_duration(v)

    @field_validator("retry_backoff")
    @classmethod
    def _backoff(cls, v):
        return _sync_backoff(v)


class HiveSyncAutoPullOverride(_Section):
    """A hive's own ``auto_pull`` keys; an absent key keeps the fleet default."""

    enabled: bool | None = Field(None, description="This hive's `auto_pull.enabled`.")
    interval: str | None = Field(None, description="This hive's `auto_pull.interval`.")

    @field_validator("interval")
    @classmethod
    def _interval(cls, v):
        return _sync_duration(v)


class HiveSyncOverride(_Section):
    """``managed_repos[].hive.sync``: a hive's own ``hive.sync`` keys, each replacing the fleet
    default for that hive only."""

    auto_commit: Literal["on", "batch"] | None = Field(
        None, description="This hive's `auto_commit` (`on` / `batch`)."
    )
    auto_push: HiveSyncAutoPushOverride | None = Field(
        None, description="This hive's `auto_push` keys."
    )
    auto_pull: HiveSyncAutoPullOverride | None = Field(
        None, description="This hive's `auto_pull` keys."
    )
    single_pusher: bool | None = Field(
        None, description="This hive's `single_pusher` (the hive.sync loop as its one pusher)."
    )
    durable_verbs: list[str] | None = Field(
        None, description="This hive's `durable_verbs` (must keep `submit` and `finish`)."
    )

    @field_validator("auto_commit", mode="before")
    @classmethod
    def _auto_commit(cls, v):
        return _sync_auto_commit(v)

    @field_validator("durable_verbs")
    @classmethod
    def _durable(cls, v):
        return _sync_durable_verbs(v)


class HivePolicyOverride(_Section):
    """A hive's own override of the fleet's off-primary write policy (``managed_repos[].hive``,
    trust-profiles ADR sections 4 and 6, bh-sxhnq). Fleet-owned, like the entry it sits in."""

    write_policy: Literal["fenced", "forward", "open"] | None = Field(
        None,
        description="This hive's off-primary write policy (`fenced`, `forward`, `open`), "
        "replacing the fleet default `hive.write_policy` for it. It moves the trust profile's "
        "value only towards more trust unless the fleet runs trusted authority.",
    )
    readiness_warning: StrictBool | None = Field(
        None,
        description="This hive's `hive.readiness_warning` (`on`/`off`): the console warning a "
        "non-primary write under the `open` policy prints. Events are counted either way.",
    )
    sync: HiveSyncOverride | None = Field(
        None,
        description="This hive's `hive.sync` keys (batch auto-commit, auto-push, auto-pull, "
        "durable verbs), each replacing the fleet default for it.",
    )

    @field_validator("readiness_warning", mode="before")
    @classmethod
    def _on_off(cls, v):
        return _readiness_switch(v)


class HiveConfig(_Section):
    """Onboarding policy (host) and the off-primary write policy (fleet) (``hive``).

    ``adopt_existing`` makes ``bh hive add`` and ``bh hive onboard`` read an existing hive's own
    bead-store identity (prefix + project id: the local checkout first, then the remote's
    ``refs/dolt/data``) instead of deriving one from the repo name, so a fresh host lands the
    hive in its own shared-server database rather than bd's generic ``beads`` (bh-ajgot,
    bh-6csoa). Opt-in; off keeps the derived identity exactly as before."""

    adopt_existing: bool = Field(
        False,
        description="Adopt an existing hive's own prefix and project id on `hive add`/`onboard` "
        "(local store, then the remote's refs/dolt/data) instead of deriving them.",
    )
    adopt_probe_timeout: int = Field(
        120,
        ge=1,
        description="Seconds a remote identity probe (git ls-remote + shallow dolt clone) may "
        "take before onboarding falls back to the derived identity.",
    )
    write_policy: Literal["fenced", "forward", "open"] | None = Field(
        None,
        description="FLEET default of the off-primary write policy (`fenced`, `forward`, "
        "`open`; trust-profiles ADR section 4); `managed_repos[].hive.write_policy` overrides it "
        "per hive. Absent: the trust profile's value (`open` for open, `forward` otherwise; "
        "`fenced` for a hive whose forwarder is not configured). A host may set it in host.yaml "
        "too, and that host override may only require more trust.",
    )
    readiness_warning: StrictBool = Field(
        True,
        description="FLEET default (`on`/`off`, per-hive override `managed_repos[].hive."
        "readiness_warning`): print one console warning per command for a non-primary write "
        "under the `open` policy. Never a refusal; events are counted either way.",
    )
    readiness_window: str = Field(
        "P7D",
        description="FLEET: ISO-8601 duration over which `bh doctor` counts readiness warnings "
        "per hive (default P7D, 7 days).",
    )
    sync: HiveSyncConfig = Field(
        default_factory=HiveSyncConfig,
        description="FLEET default of batch bead sync (trust-profiles ADR section 5): "
        "`auto_commit`, `auto_push`, `auto_pull`, `durable_verbs`; `managed_repos[].hive.sync` "
        "overrides it per hive. Every switch is off by default.",
    )

    @field_validator("readiness_warning", mode="before")
    @classmethod
    def _on_off(cls, v):
        return _readiness_switch(v)

    @field_validator("readiness_window")
    @classmethod
    def _iso8601_window(cls, v):
        try:
            parsed = _TIMEDELTA.validate_python(v)
        except ValidationError as exc:
            raise ValueError(f"not an ISO-8601 duration (want P7D / PT12H): {v!r}") from exc
        if parsed.total_seconds() <= 0:
            raise ValueError(f"hive.readiness_window must be positive: {v!r}")
        return v


# ---- release (release-order planning, bh-k2j8) --------------------------------


class ReleaseConfig(_Section):
    """Release-order planning policy (``release``) — advisory: consulted by the
    dispatcher's start-verdict and the merger's merge-order, never obeyed blindly.
    Unset (all default) falls back to today's FCFS behavior."""

    strategy: str = Field(
        "stable-versioning",
        description=(
            "Named release strategy the scorer registry resolves (release_order.py); "
            "only stable-versioning ships today."
        ),
    )
    enforce_hold: bool = Field(
        False,
        description=(
            "When true, a release:breaking bead gets a release-hold: gate filed at "
            "planning time — a hard block, not just advisory ordering."
        ),
    )
    fix_churn_budget: int = Field(
        3,
        description=(
            "Max release:fix beads flushed ahead of features in the current patch window "
            "before further fixes yield to additive work."
        ),
    )
    conflict_estimator: str = Field(
        "file-overlap",
        description=(
            "Named ConflictEstimator the start-verdict path consults; file-overlap is the "
            "bundled floor implementation."
        ),
    )
    channel_stale_days: int = Field(
        14,
        description=(
            "Days the oldest unpromoted release may sit before `bh doctor --section warnings` "
            "reports `stable` as stale; 0 disables. Default sits just above the widest gap between "
            "two consecutive beadhive releases (9.68 d over v0.1.0..v0.8.4) so it cannot fire on a "
            "quiet period. "
            "Reporting only — doctor never gates."
        ),
    )
    channel_stale_releases: int = Field(
        0,
        description=(
            "Releases `stable` may trail `latest` by before `bh doctor --section warnings` "
            "reports it as stale. Default 0 (off): at beadhive's cadence three releases can land "
            "in 0.1 days, so a count threshold fires on every ordinary patch burst. Set >0 for "
            "a slow-cadence hive."
        ),
    )
    preflight_defers_to_push: bool = Field(
        False,
        description=(
            "HOST-scoped (bh-er64ua). When true, `bh release preflight` (inside `just bump`) "
            "does not require a release proof of R, the integration branch's tip, for a hive "
            "whose config accepts release-exact AND turns on step 2 (`release_push`, trust ADR "
            "Amendment RX, RX.6): B's own release-exact run and `just release`'s step-2 read "
            "prove every release key of B before anything is pushed. Only release keys of R "
            "WITHOUT proof are deferred: a local current verdict at R that is not green, a "
            "disabled catalog key, an unresolved tree, a catalog drift or a failing always-run "
            "check at R still refuses. False (the default): R's proof is required, as before. "
            "Read from the HOST config document only; a fleet document (fleet.yaml or SQL) "
            "and a per-hive `release` override do not set it."
        ),
    )
    local_confirm_keys: list[str] = Field(
        default_factory=list,
        description=(
            "HOST-scoped (bh-wzlj6i). Attest key names `just release` runs on this host, on the "
            "release commit, before the push (trust ADR Amendment PE, PE.6): a key with a local "
            "green for that tree and command is reused, every other one executes here (never "
            "carried, never taken from a remote result). A red, an unfinished run, or a name "
            "that is not an enabled attest key refuses the release with nothing pushed. Empty "
            "(the default) runs nothing. Read from the HOST config document only; a fleet "
            "document (fleet.yaml or SQL) and a per-hive `release` override do not set it."
        ),
    )
    lane: bool = Field(
        True,
        description=(
            "HOST-scoped (bh-7yqvzp). The release lane: from the moment `just bump` dispatches "
            "the bump commit B's release-exact run until the release push ends (success, "
            "failure or abandon), every other remote validation dispatch from this frame waits "
            "at admission, in arrival order, and goes when the lane clears; it is not run "
            "locally instead and not dropped. The release's own runs are never held, and a "
            "lane whose owner process is gone is cleared with a message. True (the default) "
            "holds the lane; false restores the earlier behaviour (no lane is taken and no "
            "dispatch waits). Read from the HOST config document only; a fleet document "
            "(fleet.yaml or SQL) and a per-hive `release` override do not set it."
        ),
    )
    lane_max_hold_seconds: int = Field(
        14400,
        ge=0,
        description=(
            "HOST-scoped (bh-7yqvzp). The longest the release lane is held (seconds) when the "
            "release is neither pushed nor abandoned: past it the lane's keeper ends the lane, "
            "so a forgotten release cannot hold this frame's remote dispatches forever. "
            "0 means no bound. Read from the HOST config document only."
        ),
    )


# ---- backfill ----------------------------------------------------------------


class BackfillJudgeConfig(_Section):
    """``backfill.judge`` — the opt-in judge for backfill reconcile's fuzzy residual
    (docs/design/backfill-platform-adr.md section 4). Off by default: the deterministic lexical
    engine answers alone and no subprocess is spawned. When enabled, ``command`` speaks the
    ``bh-judge/1`` envelope on stdin/stdout and any failure falls back to deterministic. The
    standalone ``beadlog`` CLI takes the same keys as ``--judge-*`` flags and
    ``BEADLOG_JUDGE_*`` env vars."""

    enabled: bool = Field(False, description="Ask the judge command for the fuzzy residual.")
    command: str = Field(
        "bh-judge-haiku",
        min_length=1,
        description="bh-judge/1 command line (the bundled reference needs beadlog-sources[haiku] "
        "and ANTHROPIC_API_KEY in its environment).",
    )
    timeout_seconds: float = Field(
        30.0, gt=0, description="Seconds one judge call may run before it falls back."
    )
    model: str = Field(
        "claude-haiku-5-5", min_length=1, description="Model named in every bh-judge/1 request."
    )
    auto_accept: dict[str, float] = Field(
        default_factory=dict,
        description="Judgment family -> confidence (0..1) at or above which a judged verdict needs "
        "no human review. Empty (default): every judged verdict is reviewed.",
    )
    max_calls_per_run: int = Field(
        100, ge=0, description="Judge calls one run may make; past it the judge abstains."
    )
    cost_per_call_usd: float | None = Field(
        None,
        ge=0,
        description="Operator-estimated USD per judge call, used only to report a run's judge "
        "cost. Null (default): no cost is reported.",
    )
    resume: bool = Field(
        True,
        description="bh backfill history feeds the run directory's previous collation to the "
        "next run as the B5 prior, so judged queries are answered from it instead of asked again "
        "and a run stopped by max_calls_per_run continues where it stopped.",
    )
    credential: HqFnoxRef = Field(
        default_factory=HqFnoxRef,
        description="Host-local fnox lookup (config_path, profile, key) for ANTHROPIC_API_KEY; "
        "a reference only, never the value. Empty (default): the key must already be in the "
        "environment.",
    )

    @field_validator("auto_accept")
    @classmethod
    def _thresholds(cls, value: dict[str, float]) -> dict[str, float]:
        for family, threshold in value.items():
            if not family or not 0 <= threshold <= 1:
                raise ValueError(f"auto_accept[{family!r}] must be a family -> 0..1 threshold")
        return value


class BackfillGapfillConfig(_Section):
    """``backfill.timeline.gapfill`` — the opt-in, bounded ``dolt_history_*`` gap fill for beads
    that have no ``created`` row in the events table (docs/BACKFILL.md "Gap fill"). Off by
    default: ``bh backfill export --history`` reads the events table only and no history scan
    runs. When enabled it issues read-only ``SELECT`` batches of ``batch_size`` beads, each with
    ``timeout_seconds`` as its time limit. ``on_created`` (also off) instead gap-fills just the
    beads one create-mode backfill apply created."""

    enabled: bool = Field(
        False, description="Recover snapshot-level history for beads lacking a created event."
    )
    on_created: bool = Field(
        False,
        description="After a create-mode backfill apply, gap-fill only the beads that run "
        "created (bounded by batch_size / timeout_seconds); independent of enabled.",
    )
    batch_size: int = Field(
        25,
        ge=1,
        description="Beads per dolt_history scan. Each scan walks every store commit "
        "(~10 s) and returns one row per commit per bead (~3 MB of CSV per bead).",
    )
    timeout_seconds: float = Field(
        180.0, gt=0, description="Seconds one gap-fill query may run before the run stops."
    )


class BackfillTimelineConfig(_Section):
    """``backfill.timeline`` — settings of the history/timeline export (off by default)."""

    gapfill: BackfillGapfillConfig = Field(
        default_factory=BackfillGapfillConfig,
        description="Opt-in dolt_history gap fill for beads that predate the events table.",
    )


class BackfillCoverageConfig(_Section):
    """``backfill.coverage`` — link-coverage metrics (docs/BACKFILL.md "Coverage"). Off by
    default: ``bh backfill coverage`` always works when run by hand, but an applied backfill pass
    refreshes the cached state only when ``enabled`` (and the advisory ``doctor`` / ``hive ready``
    checks read it only then). ``code_types`` and ``doc_roots`` define what is measured."""

    enabled: bool = Field(
        False,
        description="Refresh the cached coverage state after every applied backfill pass.",
    )
    code_types: list[str] = Field(
        default_factory=lambda: ["bug", "chore", "feature", "task"],
        description="Bead types that count as code-bearing in the closed-beads-with-commits "
        "ratio. event, gate and molecule never count, whatever is listed.",
    )
    doc_roots: list[str] = Field(
        default_factory=lambda: ["docs"],
        min_length=1,
        description="Repo-relative directories whose *.md files are the docs-linked-to-a-bead set.",
    )
    example_limit: int = Field(
        5, ge=0, description="Top unlinked examples kept per ratio in the cached state."
    )
    warn_below: float = Field(
        0.60,
        ge=0.0,
        le=1.0,
        description="Advisory threshold applied to each cached coverage ratio by bh doctor and "
        "bh hive ready (when enabled): a ratio below it renders a warning, never a failure.",
    )


class BackfillContinuousConfig(_Section):
    """``backfill.continuous`` — keep linkage and timeline current with small incremental runs
    (docs/BACKFILL.md "Incremental and continuous backfill"). Off by default: nothing runs after a
    merge or a sync until ``enabled``. Every run is best effort (a failure warns, the merge or
    sync carries on) and reads only what moved since the pass's cursor."""

    enabled: bool = Field(
        False,
        description="Run the incremental passes after the configured triggers.",
    )
    passes: list[Literal["commits", "timeline"]] = Field(
        default_factory=lambda: ["commits", "timeline"],
        description="Incremental passes run, in order: commits (git.commits appends) and "
        "timeline (metadata.lifecycle.* facts).",
    )
    triggers: list[Literal["post-merge", "sync"]] = Field(
        default_factory=lambda: ["post-merge"],
        description="What starts a run: post-merge (after bh work merge / finish lands on the "
        "integration branch) and/or sync (after bh hive sync pulls a hive).",
    )


class BackfillHistoryConfig(_Section):
    """``backfill.history`` — settings of ``bh backfill history`` (the BeadLog history pipeline,
    docs/BACKFILL.md "History pipeline"). The command is the opt-in: nothing here runs it. Every
    default is inert: the run stops before the store is written unless ``--until apply`` says
    otherwise."""

    run_dir: str = Field(
        "",
        description="Persistent run directory (evidence.jsonl, collation.json, plan.bdlg). "
        "Empty (default): <bh home>/state/backfill-history/<hive>. --run-dir wins.",
    )
    sources: list[Literal["git", "docs", "planning", "github"]] = Field(
        default_factory=lambda: ["git", "docs", "planning"],
        description="Readers used when --sources is not given. github also needs "
        "backfill.sources.github.enabled and the tracker-github plugin enabled.",
    )
    ledgers: list[str] = Field(
        default_factory=list,
        description="Ledger names (registered hive prefixes) whose id sets resolve foreign bead "
        "tokens. Empty (default): every registered ledger (one bd export each, on first use); "
        "the hive's own ledger is always read.",
    )


class BackfillSourceConfig(_Section):
    """One reader's options (``backfill.sources.<name>``)."""

    options: dict[str, str] = Field(
        default_factory=dict,
        description="Reader options passed through verbatim (strings; lists comma-separated). "
        "A key set here wins over the typed keys of the section.",
    )


class BackfillDocsSourceConfig(BackfillSourceConfig):
    """``backfill.sources.docs`` — the docs reader."""

    formats: list[Literal["markdown", "html"]] = Field(
        default_factory=lambda: ["markdown"],
        min_length=1,
        description="Doc formats read. html is opt-in: add it to read HTML pages.",
    )
    layouts: list[str] = Field(
        default_factory=list,
        description="Layout presets of the docs reader. Empty (default): the reader's presets.",
    )


class BackfillGithubSourceConfig(BackfillSourceConfig):
    """``backfill.sources.github`` — the GitHub snapshot reader (tracker-github plugin)."""

    enabled: bool = Field(
        False,
        description="Allow the github reader (an offline read of a snapshot the tracker-github "
        "plugin wrote). Needs plugins.tracker-github.enabled too.",
    )
    snapshot: str = Field(
        "github-snapshot.json",
        min_length=1,
        description="The snapshot file, relative to the hive checkout.",
    )


class BackfillSourcesConfig(_Section):
    """``backfill.sources`` — per-reader settings of the history pipeline."""

    git: BackfillSourceConfig = Field(default_factory=BackfillSourceConfig)
    docs: BackfillDocsSourceConfig = Field(default_factory=BackfillDocsSourceConfig)
    planning: BackfillSourceConfig = Field(default_factory=BackfillSourceConfig)
    github: BackfillGithubSourceConfig = Field(default_factory=BackfillGithubSourceConfig)


class BackfillAttachConfig(_Section):
    """``backfill.collate.attach`` — B4, attaching docs to units."""

    tiers: list[Literal["explicit", "same-change", "own-add", "shared-path", "lexical"]] = Field(
        default_factory=lambda: ["explicit", "same-change", "shared-path", "lexical"],
        description="Attach tiers run, in order; drop one to turn it off. own-add is opt-in "
        "(not in the default list): a doc whose first-add commit no unit claimed becomes a "
        "doc-unit of its own, evidenced by that commit; place it after same-change.",
    )
    lexical_percent: int = Field(
        60, ge=1, le=100, description="Minimum overlap percent of the lexical tier."
    )
    lexical_min_tokens: int = Field(
        2, ge=1, description="Fewest shared tokens the lexical tier accepts."
    )
    standalone: bool = Field(True, description="Make a doc-unit of a doc no tier attached.")
    max_per_unit: int | None = Field(
        None,
        ge=1,
        description="Opt-in. Unset (default): no cap. The most docs a unit takes from the "
        "guessing tiers (shared-path, lexical); explicit and same-change attachments are exempt. "
        "A doc over the cap falls to the next tier, then stands alone.",
    )
    rename_guard: bool = Field(
        False,
        description="Opt-in. A doc moved by its first-add commit (a rename) is not attached "
        "through that commit, so a reorganising merge does not collect the docs it moved. "
        "Makes the git reader keep rename status.",
    )
    rank: Literal["evidence", "proximity"] = Field(
        "evidence",
        description="How shared-path picks among candidate units. evidence (default): most "
        "evidence, then key. proximity: nearest in time to the doc's add commit, then subject "
        "overlap, then edit size (paths touched), then key; the runner-up is recorded.",
    )


class BackfillIdentifyConfig(_Section):
    """``backfill.collate.identify`` — B5, identifying units against the baseline."""

    new_threshold: int | None = Field(
        None,
        ge=1,
        le=100,
        description="Integer percent: a unit nothing else decided whose fuzzy score is below it "
        "is NEW (inferred, reviewed). Null (default): the step is off.",
    )
    max_candidates: int = Field(
        5, ge=1, description="Baseline beads (and epics) offered to the match query."
    )
    merge_fallback: Literal["none", "commits"] = Field(
        "none",
        description="Opt-in. none (default): a merge unit that ends residual, NOISE or SKIP "
        "projects nothing (its commits are reported as hidden_commits). commits: such a merge is "
        "replaced by the commit-rule units of its commits (those include_types admits), which "
        "are identified in the same run.",
    )
    merge_identity: Literal["unit", "commits"] = Field(
        "unit",
        description="Opt-in. unit (default): a merge unit is identified by its own title. "
        "commits: a merge none of whose commits has a baseline candidate is NEW, whatever its "
        "own title matched; a merge whose commits partly match keeps the usual flow and the "
        "run records which commits matched.",
    )


class BackfillStatusConfig(_Section):
    """``backfill.collate.status`` — B6, status, dates and conflicts."""

    rules: list[
        Literal[
            "doc-draft-code-landed",
            "doc-design-only-feat",
            "doc-accepted-no-code",
            "plan-open-summary",
            "clock-doc-date",
            "clock-review-merge",
        ]
    ] = Field(
        default_factory=lambda: [
            "doc-draft-code-landed",
            "doc-design-only-feat",
            "doc-accepted-no-code",
            "plan-open-summary",
        ],
        description="Conflict rules run. The clock-* rules are opt-in.",
    )
    design_only: list[str] = Field(
        default_factory=lambda: ["design only"],
        description="Phrases that make a doc's declared status design only.",
    )
    summary_suffix: str = Field(
        "-summary.md", min_length=1, description="File-name suffix of a plan item's summary doc."
    )
    date_tolerance_days: int = Field(
        1, ge=0, description="Days a doc's declared date may differ from its add commit."
    )
    clock_tolerance_seconds: int = Field(
        86400, ge=0, description="Seconds a review may be merged before its first change."
    )
    doc_default: Literal["closed", "open", "from-doc"] = Field(
        "from-doc",
        description="Status of a unit with no evidential closure (only docs). from-doc (default): "
        "open when a doc declares a status in doc_open (or a design-only phrase), else closed; "
        "the add commit is then the unit's creation, never its close. closed: the add commit "
        "closes it (0.36 output for git-history runs). open: every such unit stays open. "
        "Evidence always wins.",
    )
    doc_open: list[
        Literal[
            "proposed", "draft", "accepted", "delivered", "superseded", "rejected", "deprecated"
        ]
    ] = Field(
        default_factory=lambda: ["draft", "proposed"],
        description="Declared doc statuses that keep a unit open under doc_default = from-doc.",
    )
    close_on_evidence: bool = Field(
        True,
        description="A re-run appends the closed transition to an open (or backfill-started) "
        "origin:backfill bead whose unit now has closing evidence (a merged change or review, a "
        "release, a closed tracker item, a plan done marker), at the evidence's own time. false "
        "leaves such beads in their current phase.",
    )
    in_progress_on_evidence: bool = Field(
        True,
        description="A unit with in-progress evidence (an opened review) gets an in_progress "
        "transition at the evidence's own time, on creation and on a re-run. false writes none.",
    )


class BackfillCollateConfig(_Section):
    """``backfill.collate`` — B3 clustering plus the B4 to B6 sub-sections, and ``create``.
    Every default is the library's own; nothing creates a bead until ``create`` is changed."""

    create: Literal["off", "propose"] = Field(
        "off",
        description="off (default): link only, units that match no bead are reported and "
        "propose nothing. propose: a unit that matches no bead is proposed as a bead (closed, "
        "or open for a draft or proposed doc under status.doc_default).",
    )
    create_priority: int = Field(
        2,
        ge=0,
        le=4,
        description="Priority (0 = highest, 4 = lowest) every bead a create-mode apply makes "
        "carries, epics and doc units included; 2 matches `bd create`. Beads made by earlier "
        "runs keep what they were stored with.",
    )
    rules: list[Literal["plan-item", "local-bead", "review", "merge", "commit"]] = Field(
        default_factory=lambda: ["plan-item", "local-bead", "review", "merge", "commit"],
        description="B3 claim rules run, in order.",
    )
    include_types: list[str] = Field(
        default_factory=lambda: ["feat"],
        description="Conventional-commit types the commit rule makes units of (* = any).",
    )
    epics: bool = Field(True, description="Group units into area epics.")
    areas: dict[str, str] = Field(
        default_factory=dict,
        description="Area overrides (a hive's own: backfill.hives.<prefix>.collate.areas): a key "
        "with a / is a path prefix, any other key renames a derived area.",
    )
    path_depth: int = Field(1, ge=1, description="Directory segments of a path-derived area.")
    min_epic_units: int = Field(2, ge=1, description="Fewest units an area needs for an epic.")
    merge_types: list[str] | None = Field(
        None,
        description="Opt-in. Unset (default): the merge rule makes a unit of every merge and "
        "derives no type. A list of merge types (conventional types, untyped, or * for any) "
        "limits the merge rule to those merges and records each unit's type; a merge left out "
        "releases its commits to the commit rule. * records the type without filtering. "
        "include_types stays commit-only.",
    )
    merge_titles: Literal["derived", "subject"] = Field(
        "derived",
        description="derived (default since 0.38): a merge unit is titled from the merge body's "
        "first line, else its first commit's subject, else a readable branch name. subject: "
        "the merge subject (0.37 titles).",
    )
    noise: list[Literal["branch-sync"]] = Field(
        default_factory=lambda: ["branch-sync"],
        description="Merge subject shapes flagged as noise (default since 0.38: branch-sync, "
        "Merge branch 'x' [into y] and Merge remote-tracking branch 'x', never a pull request "
        "merge). A flagged merge stays visible in view unit, is skipped by identify and "
        "releases its commits to the commit rule. [] flags none (0.37).",
    )
    attach: BackfillAttachConfig = Field(default_factory=BackfillAttachConfig)
    identify: BackfillIdentifyConfig = Field(default_factory=BackfillIdentifyConfig)
    status: BackfillStatusConfig = Field(default_factory=BackfillStatusConfig)


class BackfillDecisionsConfig(_Section):
    """``backfill.decisions`` — how a re-run treats a backfilled bead that was deleted."""

    on_delete: Literal["ignore", "report", "skip"] = Field(
        "ignore",
        description="ignore (default): a deleted backfilled bead's unit is proposed again. "
        "report: a re-run lists the beads the last apply created that are gone now. skip: also "
        "records a skip decision for each (`bh backfill decide --deleted <bead> skip` does the "
        "same one bead at a time, whatever this says).",
    )
    select_max: int = Field(
        200,
        ge=1,
        description="`bh backfill decide --select` refuses to decide more units than this in one "
        "run unless `--max` raises it or `--yes` is given.",
    )


class BackfillHiveOverlay(_Section):
    """``backfill.hives.<prefix>`` — one hive's overlay of the host ``backfill`` block.

    Every section of :class:`BackfillConfig` **except** ``judge`` (one host-wide credit-spending
    command stays one host-wide setting, so a ``judge`` key is rejected here) and ``hives``
    itself (overlays do not nest). Only the keys the operator wrote take effect: the overlay is
    merged key by key over the host block (mappings merge, lists and scalars replace)."""

    timeline: BackfillTimelineConfig = Field(
        default_factory=BackfillTimelineConfig,
        description="History/timeline export settings, including the opt-in dolt_history gap fill.",
    )
    coverage: BackfillCoverageConfig = Field(
        default_factory=BackfillCoverageConfig,
        description="Link-coverage metrics: what is measured and the opt-in cache refresh.",
    )
    continuous: BackfillContinuousConfig = Field(
        default_factory=BackfillContinuousConfig,
        description="Opt-in incremental backfill after merges and syncs.",
    )
    history: BackfillHistoryConfig = Field(
        default_factory=BackfillHistoryConfig,
        description="bh backfill history: run directory, default sources, ledger restriction.",
    )
    sources: BackfillSourcesConfig = Field(
        default_factory=BackfillSourcesConfig,
        description="Per-reader settings of the history pipeline (docs formats, github opt-in).",
    )
    collate: BackfillCollateConfig = Field(
        default_factory=BackfillCollateConfig,
        description="Collation options (B3 to B6) and the create mode of bh backfill history.",
    )
    decisions: BackfillDecisionsConfig = Field(
        default_factory=BackfillDecisionsConfig,
        description="Operator decisions (bh backfill decide): what a deleted bead's unit becomes.",
    )


class BackfillConfig(BackfillHiveOverlay):
    """``backfill`` — shared backfill engine settings (every behavior off by default)."""

    judge: BackfillJudgeConfig = Field(
        default_factory=BackfillJudgeConfig,
        description="Opt-in bh-judge/1 command judge for reconcile; deterministic when off.",
    )
    hives: dict[str, BackfillHiveOverlay] = Field(
        default_factory=dict,
        description="Per-hive overlays keyed by the hive's registered prefix (never derived): "
        "backfill.hives.<prefix>.<section>... overrides the host block for that hive. Host "
        "config only; judge is not overridable.",
    )


# ---- otel / observaloop -------------------------------------------------------


class GenaiConfig(_Section):
    """EXPERIMENTAL agentic GenAI span attributes (``otel.genai``)."""

    model: str = Field("", description="gen_ai.request.model for dispatcher->developer spans.")
    system: str = Field(
        "",
        description=(
            "gen_ai.system (the harness) for dispatch spans. Empty (default) defers to "
            "`harness_name()` at runtime, so a non-default harness attributes correctly."
        ),
    )


class OtelConfig(_Section):
    """OpenTelemetry — enable + point at a collector. Disabled by default."""

    enabled: bool = Field(False, description="Whether to initialize the OTel SDK.")
    endpoint: str = Field(
        "", description="OTLP collector endpoint (OTEL_EXPORTER_OTLP_ENDPOINT env wins)."
    )
    protocol: Literal["grpc", "http/protobuf"] = Field(
        "grpc", description="OTLP transport selecting the exporter class for every signal."
    )
    hive: str = Field("", description="Hive name stamped onto the Resource (`bh.hive`).")
    headers: dict[str, str] = Field(
        default_factory=dict, description="Headers threaded into every OTLP exporter constructor."
    )
    metrics_temporality: Literal["delta", "cumulative"] = Field(
        "delta", description="Preferred OTLP metric temporality."
    )
    export_timeout_seconds: float = Field(
        0.5,
        gt=0,
        le=30,
        description="Finite timeout for one OTLP exporter request.",
    )
    flush_timeout_seconds: float = Field(
        2.0,
        ge=0,
        le=30,
        description="Finite total process-exit telemetry flush budget.",
    )
    role: str = Field(
        "",
        description="`bh.role` stamped onto the Resource (the seat this process runs as).",
    )
    genai: GenaiConfig = Field(default_factory=GenaiConfig)


class ObservaloopConfig(_Section):
    """Observaloop integration — telemetry routing + per-hive profile management. Requires
    otel.enabled: true; no-op otherwise."""

    enabled: bool = Field(False, description="Enable observaloop routing (requires otel.enabled).")
    command: str = Field("observaloop", description="Override the observaloop CLI command.")
    per_worktree_container: bool = Field(
        False, description="Reserved for Mode-2 (one container per worktree); not yet active."
    )
    profile: str = Field(
        "",
        description="Observaloop profile stamped onto the Resource (BH_OBSERVALOOP_PROFILE wins).",
    )


# ---- dolt remote descriptor (bh-b1scz, docs/design/hq-dolt-remote-descriptor-adr.md) ----

#: The stable contract id other molecules cite (bh-lniwf nests the same model per store).
DOLT_REMOTE_DESCRIPTOR_CONTRACT = "dolt-remote-descriptor/v1"
DOLT_REMOTE_DEFAULT_NAME = "origin"
#: The only query keys an ``s3://`` URL may carry: Dolt's provider-addressing parameters.
DOLT_REMOTE_S3_QUERY_KEYS = frozenset({"endpoint", "region", "path-style"})
#: Schemes whose URL may carry a (password-less) login name: Git SSH routes by user.
DOLT_REMOTE_USER_SCHEMES = frozenset({"git+ssh", "ssh"})
#: Families that address one database by a storage location (bucket path or directory).
DOLT_REMOTE_LOCATION_SCHEMES = frozenset({"s3", "aws", "gs", "file", "az", "oss"})
_DOLT_REMOTE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,62}")
_DOLT_REMOTE_LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_DOLT_REMOTE_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://(.*)", re.DOTALL)
_DOLT_REMOTE_SECRET_KEY = re.compile(
    r"(key|secret|token|passw|credential|signature|sig|auth|session)", re.IGNORECASE
)


@dataclass(frozen=True)
class DoltRemoteUrlParts:
    """A Dolt remote URL split without ``urllib``'s IPv6 guess (``aws://[table:bucket]/db``)."""

    scheme: str
    userinfo: str
    host: str
    path: str
    query: tuple[tuple[str, str], ...]
    fragment: str


def _dolt_remote_error(code: str, message: str) -> PydanticCustomError:
    return PydanticCustomError(code, message)


def split_dolt_remote_url(url: str) -> DoltRemoteUrlParts:
    """Split *url* into parts, raising a value-free ``PydanticCustomError`` when malformed."""

    if not isinstance(url, str) or not url.strip():
        raise _dolt_remote_error("dolt_remote_url_required", "Dolt remote URL is required")
    if url != url.strip() or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise _dolt_remote_error(
            "dolt_remote_url_malformed", "Dolt remote URL contains whitespace or control bytes"
        )
    match = _DOLT_REMOTE_SCHEME.fullmatch(url)
    if match is None:
        raise _dolt_remote_error(
            "dolt_remote_url_malformed", "Dolt remote URL needs an explicit scheme://"
        )
    scheme, rest = match.group(1).lower(), match.group(2)
    rest, hash_mark, fragment = rest.partition("#")
    if hash_mark:
        raise _dolt_remote_error(
            "dolt_remote_url_malformed", "Dolt remote URL may not carry a #fragment"
        )
    rest, _, query_text = rest.partition("?")
    authority, slash, path = rest.partition("/")
    path = slash + path
    userinfo, at, host = authority.rpartition("@")
    if not at:
        userinfo, host = "", authority
    query: list[tuple[str, str]] = []
    if query_text:
        for item in query_text.split("&"):
            key, _, value = item.partition("=")
            if not key:
                raise _dolt_remote_error(
                    "dolt_remote_url_malformed", "Dolt remote URL has an empty query key"
                )
            query.append((key, value))
    return DoltRemoteUrlParts(scheme, userinfo, host, path, tuple(query), fragment)


def validate_dolt_remote_url(url: str) -> DoltRemoteUrlParts:
    """Reject secrets and malformed shapes; accept unknown schemes (classified at runtime)."""

    parts = split_dolt_remote_url(url)
    if parts.userinfo and (":" in parts.userinfo or parts.scheme not in DOLT_REMOTE_USER_SCHEMES):
        raise _dolt_remote_error(
            "dolt_remote_embedded_credential",
            "Dolt remote URL may not embed credentials; configure them on the host",
        )
    for key, _value in parts.query:
        if _DOLT_REMOTE_SECRET_KEY.search(key) and key.lower() not in DOLT_REMOTE_S3_QUERY_KEYS:
            raise _dolt_remote_error(
                "dolt_remote_embedded_credential",
                "Dolt remote URL may not embed credentials; configure them on the host",
            )
    if parts.query and parts.scheme != "s3":
        raise _dolt_remote_error(
            "dolt_remote_query_unsupported", "only s3:// Dolt remote URLs take query parameters"
        )
    unknown = [key for key, _ in parts.query if key.lower() not in DOLT_REMOTE_S3_QUERY_KEYS]
    if unknown:
        raise _dolt_remote_error(
            "dolt_remote_query_unsupported",
            "s3:// query keys are limited to endpoint, region and path-style",
        )
    if parts.scheme in ("file", "git+file"):
        # `git+file:///abs/repo.git` is a local Git repository carrying refs/dolt/data — the
        # form bd itself registers for a path origin — so, like file://, it has no host.
        if parts.host not in ("", "localhost") or not parts.path.startswith("/"):
            raise _dolt_remote_error(
                "dolt_remote_url_malformed", f"{parts.scheme}:// Dolt remote needs an absolute path"
            )
    elif parts.scheme in DOLT_REMOTE_LOCATION_SCHEMES:
        if not parts.host or parts.path.strip("/") == "":
            raise _dolt_remote_error(
                "dolt_remote_url_malformed",
                "object-store Dolt remote needs scheme://bucket/database-path",
            )
    elif not parts.host:
        raise _dolt_remote_error("dolt_remote_url_malformed", "Dolt remote URL needs a host")
    return parts


def dolt_remote_location(url: str) -> str | None:
    """Normalised storage location of an object-store/file URL, else ``None``.

    Two managed hives with the same location would share one Dolt history (ADR, "One location
    per database"); a different S3 ``endpoint`` is a different location, so the query stays.
    """

    try:
        parts = split_dolt_remote_url(url)
    except PydanticCustomError:
        return None
    if parts.scheme not in DOLT_REMOTE_LOCATION_SCHEMES:
        return None
    path = parts.path.rstrip("/")
    if parts.scheme == "file":
        return f"file://{os.path.normpath(path or '/')}"
    query = "&".join(f"{k.lower()}={v}" for k, v in sorted(parts.query))
    location = f"{parts.scheme}://{parts.host.lower()}{path}"
    return f"{location}?{query}" if query else location


class DoltRemoteDescriptor(_Section):
    """``dolt-remote-descriptor/v1``: the non-secret desired Dolt remote of one hive.

    Fleet-owned (``managed_repos[].dolt_remote``). Absent means today's behaviour.
    Credentials never live here — ``credentials`` only names a host-local profile.
    """

    url: str = Field(description="Dolt remote URL (s3://bucket/path, file:///abs, git+ssh://…).")
    name: str = Field(
        DOLT_REMOTE_DEFAULT_NAME, description="Canonical Dolt remote name to register it under."
    )
    credentials: str = Field(
        "",
        description="Host credential profile label (dolt.remote_credentials.<label>); "
        "empty = ambient AWS SDK chain.",
    )

    @field_validator("url", mode="before")
    @classmethod
    def _valid_url(cls, value):
        if not isinstance(value, str):
            raise _dolt_remote_error("dolt_remote_url_required", "Dolt remote URL is required")
        validate_dolt_remote_url(value)
        return value

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value):
        if not _DOLT_REMOTE_NAME.fullmatch(value):
            raise _dolt_remote_error("dolt_remote_name_invalid", "invalid Dolt remote name")
        return value

    @field_validator("credentials")
    @classmethod
    def _valid_label(cls, value):
        if value and not _DOLT_REMOTE_LABEL.fullmatch(value):
            raise _dolt_remote_error(
                "dolt_remote_credentials_label_invalid", "invalid credential profile label"
            )
        return value


class DoltRemoteCredentialConfig(_Section):
    """HOST-local credential source for one ``credentials`` label. Never holds a secret value:
    ``fnox`` entries are lookups resolved through the host's fnox broker at call time."""

    source: Literal["ambient", "instance-role", "aws-profile", "fnox"] = Field(
        "ambient",
        description="ambient = AWS SDK chain; instance-role = trust instance metadata; "
        "aws-profile = set AWS_PROFILE; fnox = read keys through the fnox broker.",
    )
    aws_profile: str = Field("", description="AWS profile name for source=aws-profile.")
    access_key_id: HqFnoxRef = Field(default_factory=HqFnoxRef)
    secret_access_key: HqFnoxRef = Field(default_factory=HqFnoxRef)
    session_token: HqFnoxRef = Field(default_factory=HqFnoxRef)
    s3_checksums: Literal["", "when_required"] = Field(
        "",
        description="Opt-in relaxed AWS SDK checksum handling for this profile (bh-81gpj). "
        "when_required sets AWS_RESPONSE_CHECKSUM_VALIDATION and "
        "AWS_REQUEST_CHECKSUM_CALCULATION to when_required in every dolt/bd env using the "
        "profile and in the rendered server credentials file. Needed for Garage multipart "
        "objects. Empty (default) = SDK default.",
    )

    @model_validator(mode="after")
    def _complete_source(self):
        if self.aws_profile and not re.fullmatch(r"[A-Za-z0-9_.+-]{1,64}", self.aws_profile):
            raise ValueError("invalid AWS profile name")
        if self.source == "aws-profile" and not self.aws_profile:
            raise ValueError("source aws-profile needs aws_profile")
        if self.source == "fnox":
            for ref in (self.access_key_id, self.secret_access_key):
                if not (ref.config_path and ref.profile and ref.key):
                    raise ValueError("source fnox needs access_key_id and secret_access_key refs")
        return self


# ---- dolt / dimensions / passthrough / log / archive / metadata --------------


class DoltConfig(_Section):
    """Optional Dolt SQL server backend (bh's own docker-compose-managed one — `dolt.py` /
    docs/DOLT.md — NOT bd's shared `dolt sql-server`, which is a different subsystem).

    Deliberately still ONE field after `bh-areg.3` (store-engine liveness reporting): bd
    already owns its own server's mode/endpoint declaration (`shared-server: true` /
    `BEADS_DOLT_SHARED_SERVER=1`, `BEADS_DOLT_SERVER_HOST`/`_PORT`, and the persisted
    `dolt_mode` in `.beads/metadata.json`) — a bh-side mirror here would be a second place to
    declare the same fact, with no mechanism keeping the two in sync. See
    docs/design/dolt-store-engine-liveness-adr.md for the detection-over-configuration
    reasoning; `dolt_health.py` reads bd's own signals directly instead of adding keys here.
    """

    backend: Literal["colima", "docker", "podman", "none"] = Field(
        "docker",
        description="Container runtime pre-step (none = no probe, external Dolt server).",
    )
    remote_credentials: dict[str, DoltRemoteCredentialConfig] = Field(
        default_factory=dict,
        description="HOST-local credential profiles for HQ Dolt remote descriptors, keyed by "
        "the descriptor's `credentials` label (bh-b1scz). Lookups only, never secret values.",
    )

    server_credentials: str = Field(
        "",
        description="Label of a dolt.remote_credentials profile whose resolved AWS environment "
        "bh injects into the shared dolt sql-server when bh starts it (bh-pphik). In server "
        "mode the sql-server, not the bd client, performs the s3:// transfer and only sees "
        "its own start-up environment; one credential per host. Empty (default) = bh adds "
        "nothing: the server inherits whatever its parent environment carries.",
    )

    @field_validator("server_credentials")
    @classmethod
    def _valid_server_label(cls, value):
        if value and not _DOLT_REMOTE_LABEL.fullmatch(value):
            raise _dolt_remote_error(
                "dolt_remote_credentials_label_invalid", "invalid credential profile label"
            )
        return value

    @field_validator("remote_credentials")
    @classmethod
    def _valid_labels(cls, value):
        for label in value:
            if not _DOLT_REMOTE_LABEL.fullmatch(label):
                raise _dolt_remote_error(
                    "dolt_remote_credentials_label_invalid", "invalid credential profile label"
                )
        return value


class DimensionConfig(_Section):
    """One non-identity label dimension (``dimensions.<name>``)."""

    description: str = Field("", description="Human-readable description of this dimension.")
    values: list[str] | None = Field(
        None,
        description=(
            "Closed set of valid values; omit for an open set (any value accepted); "
            "[] locks the dimension (closed but reserved)."
        ),
    )


class ExcludeConfig(_Section):
    """git-workspace repos bh ignores."""

    orgs: list[str] = Field(
        default_factory=list, description="Org names label sync/hive init skip."
    )
    repos: list[str] = Field(
        default_factory=list,
        description='Repos ("<group>/<org>/<repo>") label sync/hive init skip.',
    )


class OrgEntry(_Section):
    """One ``orgs.<name>`` entry — org-code policy."""

    code: str | None = Field(None, description="Short org code for the required-prefix policy.")
    policy: Literal["required", "personal"] | None = Field(
        None,
        description="required: org-native repos must use <code>-<repo>; personal: a suggestion.",
    )


class PassthroughConfig(_Section):
    """Passthrough gating for the raw `bh bd` / `bh git` escape hatches."""

    bd_enabled: bool = Field(False, description="Whether the `bh bd` passthrough runs.")
    git_enabled: bool = Field(True, description="Whether the `bh git` passthrough runs.")


class LogConfig(_Section):
    """Diagnostics logging (structlog dual-mode pipeline)."""

    format: Literal["auto", "rich", "json"] = Field(
        "auto", description="auto detects TTY (rich) vs non-interactive (json)."
    )
    level: Literal["debug", "info", "warning", "error", "critical"] = Field(
        "info", description="Minimum level for diagnostics."
    )


class DoctorConfig(_Section):
    """`bh doctor` section selection (bh-eetg8k)."""

    skip_sections: list[str] = Field(
        default_factory=list,
        description=(
            "Doctor sections a plain `bh doctor` does not run (default: none). Each is "
            'reported as "skipped (... use --full)" in text and JSON. `bh doctor --full` runs '
            "all, `--section NAME` runs only NAME."
        ),
    )


class ArchiveConfig(_Section):
    """Soft-archive graveyard for retired hives."""

    dir: str | None = Field(None, description="Root directory for soft-archived clones.")
    window_days: int = Field(
        30, description="Days an archived clone is kept before eligible for pruning."
    )


class BackupConfig(_Section):
    """Retention policy for the four backup roots (``bh backup``, bh-cmqp.2 / bh-5009a — see
    ``docs/design/backup-retention-boundary-adr.md`` for the boundary between them). Host-scoped:
    how much of THIS host's disk each root may keep is a local tuning knob, not fleet policy."""

    hq_keep: int = Field(
        3,
        description=(
            "Dated sets kept under $BH_HOME/backups/hq/ (newest first); pruned automatically "
            "right after `bh hq init` takes and verifies a new one. Never clamped below 1 — a "
            "fresh backup is always left restorable."
        ),
    )
    hive_cap_mb: int = Field(
        500,
        description=(
            "Size threshold (MB) for <hive>/.beads/backup/ (bd's own Dolt-native backup) "
            "past which `bh backup reclaim --root hive` rotates it. Below the cap, reclaim "
            "is a no-op."
        ),
    )
    hive_rotate_keep: int = Field(
        3,
        description=(
            "Rotated .beads/backup.<timestamp>/ generations kept after a `--root hive` "
            "reclaim (newest first)."
        ),
    )
    migrate_keep: int = Field(
        3,
        description=(
            "Pre-migration backup sets kept PER HIVE under $BH_HOME/backups/migrate/ (newest "
            "first); pruned automatically right after `bh hive migrate-storage` verifies a new "
            "one."
        ),
    )
    total_warn_mb: int = Field(
        2048,
        description=(
            "Total across every backup root past which `bh backup usage` warns. 0 disables "
            "the warning."
        ),
    )


class AlertsConfig(_Section):
    """Host-local disk-pressure policy for the agent-steering alert surface."""

    worktree_cap_mb: int = Field(
        5120,
        ge=0,
        description=(
            "Per-hive managed-worktree footprint cap in MB. Above this, `bh alerts show` "
            "asks an operator to dispatch cleanup. 0 disables this alert."
        ),
    )
    disk_free_floor_mb: int = Field(
        10240,
        ge=0,
        description=(
            "Host-root filesystem free-space floor in MB. Below this, `bh alerts show` asks "
            "an operator to reclaim capacity from the filesystem mounted at `/`. 0 disables "
            "this alert."
        ),
    )
    worktree_filesystem_free_floor_mb: int = Field(
        10240,
        ge=0,
        description=(
            "Free-space floor in MB for the filesystem containing the configured worktree "
            "root. Below this, `bh alerts show` asks an operator to prune worktrees or move "
            "the root to a filesystem with more capacity. When omitted from an existing "
            "config, inherits `disk_free_floor_mb`. 0 disables this alert."
        ),
    )


class MetadataConfig(_Section):
    """Workspace-metadata cache."""

    ttl: float = Field(
        300,
        description="Coarse TTL backstop in seconds. 0=always-fresh, negative=never-expire.",
    )
    background_reload: bool = Field(
        True, description="Whether per-repo invalidation kicks a threaded background refresh."
    )


# ---- claude / git_workspace / orca --------------------------------------------


class ClaudeConfig(_Section):
    """Claude Code plugin distribution — how `bh hive init --claude` installs seat agents +
    role skills."""

    source: Literal["plugin", "copy"] = Field(
        "plugin",
        description="plugin: install via the marketplace. copy: legacy copy-into-repo.",
    )
    scope: Literal["user", "project"] = Field(
        "user", description="Install scope for the bh plugin."
    )
    marketplace: str = Field(".", description="Marketplace path/identifier for the bh plugin.")
    plugin: str = Field("bh", description="Name of the Claude Code plugin vending seat agents.")


class GitWorkspaceConfig(_Section):
    """git-workspace repo-group config and workspace-root ownership policy.

    There is no ``enabled`` flag: git-workspace is a required dependency. ``mode`` and
    ``root`` instead decide whether bh owns the clone root or consumes an operator-owned
    workspace. Root resolution itself remains centralized in :mod:`beadhive.identity`.
    """

    mode: Literal["internal", "external"] | None = Field(
        None,
        description=(
            "internal: bh owns <bh home>/ws. external: use $GIT_WORKSPACE, an explicit root, "
            "or the legacy ~/workspace. Unset preserves a populated legacy workspace and "
            "otherwise defaults to internal."
        ),
    )
    root: str | None = Field(
        None,
        description=(
            "Explicit external workspace root. Rejected with mode: internal; relocate an "
            "internal workspace by moving the complete bh home with $BH_HOME."
        ),
    )

    path: str | None = Field(
        None,
        description=(
            "Explicit workspace*.toml path — the escape hatch, and it always wins. Unset, bh "
            "takes the first of $GIT_WORKSPACE/workspace*.toml (externally managed) then "
            "<hq_dir>/workspace*.toml (internally managed — inherited by cloning HQ)."
        ),
    )
    hive_match: Literal["flexible", "prefix", "triplet"] = Field(
        "flexible", description="How `bh -r <id> ...` resolves a hive."
    )

    @model_validator(mode="after")
    def _root_is_external_only(self) -> GitWorkspaceConfig:
        if self.mode == "internal" and self.root:
            raise ValueError(
                "git_workspace.root cannot be set with git_workspace.mode: internal; "
                "remove root or use mode: external. To relocate the internal workspace, "
                "set $BH_HOME."
            )
        return self


class OrcaWorktreesConfig(_Section):
    """``orca.worktrees`` in its expanded (mapping) form."""

    enabled: bool = Field(False, description="Whether orca worktree delegation is flagged on.")
    fallback: bool = Field(
        False, description="Whether orca falls back gracefully when its runtime is down."
    )


class OrcaConfig(_Section):
    """orca — repo registry integration (first plugin)."""

    enabled: bool = Field(False, description="Whether orca (repo registry integration) is on.")
    worktrees: bool | OrcaWorktreesConfig = Field(
        False, description="Bare bool, or {enabled, fallback} for the expanded form."
    )
    data_path: str | None = Field(
        None, description="Path to orca's on-disk state (orca-data.json)."
    )


class RepowiseConfig(_Section):
    """repowise — optional local codebase index integration."""

    enabled: bool = Field(False, description="Enable the repowise index integration.")


class HitchConfig(_Section):
    """Optional integration with agent-hitch (docs/design/managed-harness-config-adr.md,
    Amendment 2) — resolves a seat's Hitch Pack profile into a Config Directory and launches a
    harness against it via `bh plugin hitch up <target> <profile>`.

    No AND-gate on another plugin (unlike orca, which requires git-workspace because it
    registers git-workspace's own clones): hitch shares no data or state with git-workspace /
    orca / observaloop, so it is independently enable-able.
    """

    enabled: bool = Field(False, description="Enable the hitch launch integration.")
    command: str = Field("hitch", description="Override the hitch CLI command/path.")
    repo: str | None = Field(
        None,
        description=(
            "Path to the agent-hitch checkout providing profiles/local.yaml + "
            "catalogs/local.yaml + packs/. Required to actually launch."
        ),
    )
    root: str | None = Field(
        None,
        description="Persistent Config Directory root (ephemeral=false only); default "
        "~/.beadhive/hitch.",
    )


class HerdrConfig(_Section):
    """Optional Herdr agent-pane defaults.

    Herdr, rather than Beadhive, owns the installed agent-kind vocabulary.  This
    schema consequently validates only that an operator supplied a non-empty
    string; the Herdr launch boundary checks it against the live supported list.
    """

    kind: str | None = Field(
        None,
        description=(
            "Preferred Herdr agent kind (for example claude or codex). The installed Herdr "
            "CLI validates supported values when a pane is launched."
        ),
    )

    @field_validator("kind")
    @classmethod
    def _kind_is_nonempty(cls, value):
        if value is not None and (not value.strip() or value != value.strip()):
            raise ValueError("herdr.kind must be a non-empty, trimmed agent kind")
        return value


# ---- plugins.tracker-github (tracker-adapter-plugin-adr.md section 3) -------------
# Host-owned authority for the `tracker-github` plugin. Every switch is off and every boolean is
# STRICT, so a hand-edited `"false"` is invalid rather than truthy. There is deliberately no
# `repo` key: owner and repository come from the bound hive's identity triplet (ADR B2), and no
# key can hold a credential, a command or an approval. Validation messages never repeat a value.

TRACKER_GITHUB_CREDENTIAL_SOURCES: tuple[str, ...] = ("env", "gh")


class _QuietSection(_Section):
    """A section whose ValidationError never repeats an input value (validated standalone by
    fragment composition and the composition root, where a caller may format ``str(exc)``)."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class TrackerGithubFlag(_QuietSection):
    """One strict, default-off operation switch."""

    enabled: StrictBool = Field(False, description="Enable this operation (default off).")


class TrackerGithubCredential(_QuietSection):
    """Where the ambient credential is looked up; names and precedence only, never a value."""

    sources: list[Literal["env", "gh"]] = Field(
        default_factory=lambda: list(TRACKER_GITHUB_CREDENTIAL_SOURCES),
        description="Credential source names in precedence order (`env`: GH_TOKEN/GITHUB_TOKEN; "
        "`gh`: the gh CLI). Empty means anonymous reads only.",
    )

    per_invocation_cache: StrictBool = Field(
        False,
        description=(
            "Keep the first token resolved in memory for the rest of ONE command, instead of "
            "deriving it again for every GitHub operation (one `gh auth token` each). Opt-in, "
            "default off: it is the one exception to the never-cached credential, never written "
            "or logged, and a token rotated or revoked mid-command is not picked up until the "
            "next command."
        ),
    )

    @field_validator("sources")
    @classmethod
    def _unique_sources(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("credential sources must be unique members of: env, gh")
        return value


class TrackerGithubRead(_QuietSection):
    """Read operations (`issues.read`, `comments.read`) and their scope."""

    issues: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag, description="`issues.read` (default off)."
    )
    comments: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag, description="`comments.read` (default off)."
    )
    labels: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag,
        description="`labels.read`: read the repository's label definitions (default off).",
    )
    include_closed: StrictBool = Field(
        True, description="Scope within a read: include closed issues. Not a feature switch."
    )
    page_size: int | None = Field(
        None, strict=True, ge=1, le=100, description="Listing page size (1-100); unset = API."
    )


class TrackerGithubRetry(_QuietSection):
    """The adapter's retry budget."""

    max_retries: int = Field(3, strict=True, ge=0, description="Retries per request.")
    max_single_wait_seconds: float = Field(
        60, strict=True, gt=0, allow_inf_nan=False, description="Longest single wait."
    )
    max_total_wait_seconds: float = Field(
        120,
        strict=True,
        gt=0,
        allow_inf_nan=False,
        description="Total wait budget; at least max_single_wait_seconds.",
    )

    @model_validator(mode="after")
    def _single_within_total(self):
        if self.max_single_wait_seconds > self.max_total_wait_seconds:
            raise ValueError(
                "retry.max_single_wait_seconds must not exceed retry.max_total_wait_seconds"
            )
        return self


class TrackerGithubLabels(_QuietSection):
    """`labels.change`: necessary, never sufficient (each write needs a single-use grant)."""

    enabled: StrictBool = Field(False, description="Enable `labels.change` (default off).")
    owned_prefixes: list[str] = Field(
        default_factory=list,
        description="Label prefixes Beadhive owns; empty means no label write is possible.",
    )

    @field_validator("owned_prefixes")
    @classmethod
    def _nonempty_prefixes(cls, value):
        if any(not item or item != item.strip() for item in value):
            raise ValueError("write.labels.owned_prefixes entries must be non-empty and trimmed")
        return value

    @model_validator(mode="after")
    def _enabled_needs_an_owned_prefix(self):
        # Fail closed at load: an enabled write with nothing it may touch can only be a mistake.
        if self.enabled and not self.owned_prefixes:
            raise ValueError(
                "write.labels.enabled needs a non-empty write.labels.owned_prefixes "
                "(an empty list means no label write is possible)"
            )
        return self


class TrackerGithubWrite(_QuietSection):
    """Write operations. Enabling one is necessary, never sufficient."""

    comment: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag, description="`comment.create` (default off)."
    )
    labels: TrackerGithubLabels = Field(default_factory=TrackerGithubLabels)
    label_definitions: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag,
        description="`labels.define`: create or update repository label definitions "
        "(default off; each use needs an operator-approved single-use grant).",
    )
    issue_close: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag,
        description="`issue.close`: close an issue with its reason (completed, not_planned or "
        "duplicate), never touching its labels (default off; each use needs an "
        "operator-approved single-use grant).",
    )
    issue_reopen: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag,
        description="`issue.reopen`: reopen a closed issue on the operator's say "
        "(`bh work outbox reopen`), never touching its labels (default off; each use needs an "
        "operator-approved single-use grant).",
    )
    issue_type: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag,
        description="`issue.type`: read an issue's type and set it to one the organization "
        "defines, never touching its labels (default off; each write needs an operator-approved "
        "single-use grant).",
    )
    issue_fields: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag,
        description="`issue.fields`: read an issue's field values and set the named ones (such "
        "as Priority) to an option the organization defines, never touching its labels or other "
        "fields (default off; each write needs an operator-approved single-use grant).",
    )


class TrackerGithubConfig(_QuietSection):
    """``plugins.tracker-github`` — the GitHub tracker adapter plugin (host-owned).

    Off unless configured: no owner, no port and no network while ``enabled`` is false. A store
    binding (``managed_repos[].stores.public.adapter``) never enables anything here.
    """

    enabled: StrictBool = Field(False, description="The plugin's own gate (default off).")
    base_url: str | None = Field(
        None,
        description="GitHub Enterprise Server API prefix (https, no userinfo, query or "
        "fragment); unset = the public API.",
    )
    credential: TrackerGithubCredential = Field(default_factory=TrackerGithubCredential)
    read: TrackerGithubRead = Field(default_factory=TrackerGithubRead)
    http_cache: TrackerGithubFlag = Field(
        default_factory=TrackerGithubFlag,
        description="Conditional requests for the id-reconcile pass (default off).",
    )
    timeout_seconds: float = Field(
        30,
        strict=True,
        gt=0,
        allow_inf_nan=False,
        description="Seconds before a connect or read is abandoned (finite; default 30). "
        "A number greater than zero: zero, negative, boolean and non-numeric values are "
        "refused, and there is no way to disable the timeout.",
    )
    retry: TrackerGithubRetry = Field(default_factory=TrackerGithubRetry)
    write: TrackerGithubWrite = Field(default_factory=TrackerGithubWrite)

    @field_validator("timeout_seconds")
    @classmethod
    def _timeout_within_cap(cls, value):
        # A validator, not `le=`: the cap is a correctness limit enforced here and in the adapter
        # transport from one shared constant, and must not alter the published config JSON
        # schema. Refused, never clamped; the value is not repeated.
        if value > MAX_REQUEST_TIMEOUT_SECONDS:
            # The error type carries the bound: the persisted-document gate reports only the
            # field path and this code, so `config set`/load name the key and the cap.
            raise PydanticCustomError(
                f"timeout_seconds_above_{MAX_REQUEST_TIMEOUT_SECONDS}",
                f"timeout_seconds must be at most {MAX_REQUEST_TIMEOUT_SECONDS} seconds",
            )
        return value

    @field_validator("base_url")
    @classmethod
    def _https_api_prefix(cls, value):
        if value is None:
            return value
        # Never repeat the value: a URL can carry userinfo, i.e. a credential.
        try:
            parts = urlsplit(value)
            valid_port = parts.port is None or parts.port > 0
        except ValueError:
            parts, valid_port = None, False
        if (
            parts is None
            or not valid_port
            or parts.scheme != "https"
            or not parts.hostname
            or "@" in parts.netloc
            or "?" in value
            or "#" in value
        ):
            raise ValueError("base_url must be an https URL without userinfo, query or fragment")
        return value


# ---- plugins.beadlog-xtdb (beadlog-format-adr.md amendment A6, bh-cntr0) -----------
# Host-owned settings of the opt-in XTDB BeadLog store plugin (capability `beadlog.store`).
# Off by default. bh never starts, stops or upgrades the node: these keys only tell bh where the
# operator's loopback node is and what doctor checks. No key can hold the password: it comes from
# the host's fnox secret broker through `credential`, and a DSN that embeds one is refused.

#: The XTDB 2.2.0 image digest the loader and the bh-cntr0 operational spike validated.
BEADLOG_XTDB_VALIDATED_IMAGE = (
    "ghcr.io/xtdb/xtdb@sha256:a6a426505b95a36e4e0e1d0de88efcf4220cb6bde8f1f5e594b0a1f92a948a77"
)
_DIGEST_PINNED_IMAGE_RE = re.compile(r"[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}")
_CONNINFO_PASSWORD_RE = re.compile(r"(?:^|\s)password\s*=", re.IGNORECASE)


class BeadlogXtdbConfig(_QuietSection):
    """``plugins.beadlog-xtdb`` — the XTDB BeadLog store plugin (host-owned; off by default).

    Enabling it makes ``bh backfill apply|export --store xtdb`` reach the operator-run node named
    by ``dsn``; ``bh plugin beadlog-xtdb doctor`` checks the node and this host. Nothing here
    starts a node, and no key holds a secret.
    """

    enabled: StrictBool = Field(False, description="The plugin's own gate (default off).")
    dsn: str = Field(
        "host=127.0.0.1 port=5432 user=xtdb dbname=xtdb",
        description="libpq connection string (key=value or postgresql:// URI) of the loopback "
        "XTDB pgwire port. Never a password: one embedded here is refused; the password comes "
        "from `credential`.",
    )
    credential: HqFnoxRef = Field(
        default_factory=HqFnoxRef,
        description="Host-local fnox lookup (config_path, profile, key) of the node's "
        "XTDB_PASSWORD; the value is resolved by the secret broker when needed and never stored, "
        "logged or echoed. Unset = no password (doctor reports it).",
    )
    image: str = Field(
        BEADLOG_XTDB_VALIDATED_IMAGE,
        description="The digest-pinned XTDB image the operator runs (`<repo>@sha256:<64 hex>`; "
        "a tag such as `latest` is refused). Doctor warns when it is not the validated digest.",
    )
    data_dir: str = Field(
        "",
        description="Absolute host path mounted as the node's /var/lib/xtdb, for the doctor's "
        "filesystem check (a tmpfs or ramfs directory is refused). Unset = not checked.",
    )
    health_url: str = Field(
        "http://127.0.0.1:8080/healthz/alive",
        description="The node's loopback healthz URL, probed with GET (the stock image "
        "HEALTHCHECK sends HEAD, which XTDB answers 405).",
    )

    @field_validator("dsn")
    @classmethod
    def _no_secret_in_dsn(cls, value):
        # Never repeat the value: it is the field most likely to carry a pasted password.
        text = value.strip()
        if text.lower().startswith(("postgresql://", "postgres://")):
            try:
                parts = urlsplit(text)
                has_password = parts.password is not None or "password=" in parts.query.lower()
            except ValueError:
                raise ValueError("dsn is not a valid postgresql:// URI") from None
            if has_password:
                raise ValueError("dsn must not embed a password; use `credential` (fnox)")
        elif _CONNINFO_PASSWORD_RE.search(text):
            raise ValueError("dsn must not embed a password; use `credential` (fnox)")
        return value

    @field_validator("image")
    @classmethod
    def _digest_pinned(cls, value):
        if not _DIGEST_PINNED_IMAGE_RE.fullmatch(value):
            raise ValueError("image must be pinned by digest: <repository>@sha256:<64 hex>")
        return value

    @field_validator("data_dir")
    @classmethod
    def _absolute_data_dir(cls, value):
        if value and not Path(value).is_absolute():
            raise ValueError("data_dir must be an absolute path")
        return value

    @field_validator("health_url")
    @classmethod
    def _http_health_url(cls, value):
        try:
            parts = urlsplit(value)
            valid_port = parts.port is None or parts.port > 0
        except ValueError:
            parts, valid_port = None, False
        if (
            parts is None
            or not valid_port
            or parts.scheme not in {"http", "https"}
            or not parts.hostname
            or "@" in parts.netloc
        ):
            raise ValueError("health_url must be an http(s) URL without userinfo")
        return value


# ---- intake.external (external-intake-module-adr.md section 15) -------------------


class IntakeDiscoveryConfig(_QuietSection):
    """``intake.external.discovery`` — the opt-in host-daemon discovery timer (everything off).

    The timer runs pull-only discovery (the same upsert as `bh work import`; never a tracker or a
    public-store write) every ``interval_seconds``. It runs only when ``intake.external.enabled``
    AND ``discovery.enabled`` are both true; ``interval_seconds`` has no default, so enabling the
    timer without choosing a cadence fails validation instead of picking one for the operator.
    """

    enabled: StrictBool = Field(
        False, description="Run the host-daemon discovery timer (default off)."
    )
    interval_seconds: float | None = Field(
        None,
        gt=0,
        le=604_800,
        description="Seconds between discovery runs. Required when `enabled` is true.",
    )
    full_reconcile_every: int = Field(
        24,
        ge=1,
        le=100_000,
        description=(
            "Every Nth timer run is a full pass (all issues including closed, then the id "
            "reconcile that marks `source_missing`); the rest resume from the checkpoint."
        ),
    )

    @model_validator(mode="after")
    def _interval_is_chosen_when_enabled(self) -> IntakeDiscoveryConfig:
        if self.enabled and self.interval_seconds is None:
            raise ValueError("discovery.enabled needs discovery.interval_seconds")
        return self


class IntakeCommentsConfig(_QuietSection):
    """``intake.external.comments`` — comment ingestion for bound reports (everything off).

    With ``enabled`` (and ``intake.external.enabled``) `bh work thread ingest` reads a bound
    report's issue comments into its private thread record and `bh work thread show` reports what
    is new since the last triage read. It only ever READS the tracker (it also needs the tracker
    plugin's ``read.comments.enabled``) and never writes the public store; replies stay the
    outbox's, each approved by an operator.
    """

    enabled: StrictBool = Field(
        False, description="Ingest the comments of bound reports' issues (default off)."
    )
    deletion_confirmations: int = Field(
        2,
        ge=1,
        le=100,
        description=(
            "Complete comment-id snapshots that must agree a comment is gone before it is "
            "tombstoned."
        ),
    )
    purge_deleted_bodies: StrictBool = Field(
        True,
        description=(
            "Drop a tombstoned comment's latest body (its digest is kept; this is not erasure)."
        ),
    )
    max_body_chars: int | None = Field(
        None,
        ge=0,
        le=10_000_000,
        description="Optional cap on a stored comment body (its digest is of the full body).",
    )


class IntakeMilestonesConfig(_QuietSection):
    """``intake.external.milestones`` — which delivery milestones DRAFT an outbox record.

    A milestone only ever drafts: nothing is sent without an operator's per-record approval, and
    nothing drafts unless ``intake.external.outbox.enabled`` is on as well. All off by default.
    """

    draft_on_merge: StrictBool = Field(
        False,
        description=(
            "Draft a `merged` progress notice when linked work merges (default off); "
            "the completion milestone drafts its record regardless."
        ),
    )
    draft_on_release: StrictBool = Field(
        False,
        description=(
            "Draft a `released` progress notice when a release is verified (default off); "
            "the completion milestone drafts its record regardless."
        ),
    )
    append_release_to_closed: StrictBool = Field(
        False,
        description="Also draft the `released` notice (comment only) for a closed report (off).",
    )
    catch_up_on_link: StrictBool = Field(
        False,
        description=(
            "When `bh work link` (or `accept --work`) links a report to work that already merged, "
            "give it the milestones it missed from the merge (and verified release) another "
            "tracking report recorded: `delivery:merged`/`released`, a record where drafting is "
            "on, then the completion policy (default off: the report stays `delivery:pending`)."
        ),
    )
    draft_on_start: StrictBool = Field(
        False,
        description=(
            "Draft a `started` record for each report that tracks work when that work is claimed "
            "for the first time; a re-claim, a resume or a claim after an abandon drafts nothing "
            "(default off; a failure never fails the claim)."
        ),
    )
    draft_on_blocked: StrictBool = Field(
        False,
        description=(
            "Allow `bh work delivery blocked <work> --reason <public text>` to draft a `blocked` "
            "record for each report that tracks the work (default off)."
        ),
    )
    draft_on_deprioritised: StrictBool = Field(
        False,
        description=(
            "Allow `bh work delivery deprioritised <work> --reason <public text>` to draft a "
            "`deprioritised` record for each report that tracks the work (default off)."
        ),
    )


class IntakeNeedsInfoConfig(_QuietSection):
    """``intake.external.needs_info`` — waiting for a bound report's reporter (everything off).

    With ``enabled`` (and ``intake.external.enabled``) `bh work needs-info <report> --ask <text>`
    drafts the question as a supervised reply (it also needs ``outbox.enabled``, and
    ``comments.enabled`` so the reply can be heard) and moves the report to
    ``intake:needs-info``; `bh work wake <report>` moves it back to ``intake:untriaged`` once its
    thread holds a reporter's reply. ``sweep`` additionally allows `bh work wake --all` over every
    waiting report. Nothing here sends: the question posts only after an operator approves it.
    """

    enabled: StrictBool = Field(
        False,
        description=(
            "Allow `bh work needs-info` and `bh work wake <report>` for bound reports "
            "(default off)."
        ),
    )
    sweep: StrictBool = Field(
        False,
        description=(
            "Allow `bh work wake --all` to wake every waiting report its reporter answered; "
            "needs `enabled` too (default off)."
        ),
    )


#: GitHub's documented general content-creation limits (80 a minute, 500 an hour): the defaults
#: and the hard upper bounds of the outbox write pace (``bh-eqtxv``). The intake module's
#: ``MAX_WRITES_PER_MINUTE`` / ``MAX_WRITES_PER_HOUR`` hold the same figures (a test pins them).
OUTBOX_MAX_WRITES_PER_MINUTE = 80
OUTBOX_MAX_WRITES_PER_HOUR = 500


class IntakeOutboxConfig(_QuietSection):
    """``intake.external.outbox`` — the per-hive opt-in for communication records.

    Enabling it lets milestones draft records and lets an operator approve them; it never sends
    anything by itself, and the adapter's own write flag and a per-record approval minting a
    single-use grant are still required to post. ``labels_enabled`` is the separate switch for
    the ``labels.change`` operation: without it (and ``enabled``) no label operation can be
    approved or sent, whatever the adapter's labels capability allows. ``batch_recheck_seconds``
    bounds how long a one-process batch reuses its host check (``bh-pc9rf``).
    ``send_writes_per_minute`` / ``send_writes_per_hour`` pace every outbox write request on the
    host (``bh-eqtxv``): on by default at GitHub's documented content-creation limits, which are
    also their hard upper bounds (a safety limit: a larger value is refused, never clamped).
    """

    enabled: StrictBool = Field(
        False, description="Allow outbox records to be drafted and approved (default off)."
    )
    labels_enabled: StrictBool = Field(
        False,
        description=(
            "Allow `labels.change` operations to be approved and sent; needs `enabled` too and "
            "is separate from the tracker plugin's labels capability (default off)."
        ),
    )
    mode: Literal["supervised"] = Field(
        "supervised", description="The only accepted mode: every send needs an operator approval."
    )
    batch_recheck_seconds: int = Field(
        0,
        ge=0,
        description=(
            "How long a one-process batch (`bh work outbox send-approved`, `bh work labels "
            "approve --batch`) reuses its primary-host check and epoch read before taking them "
            "again; every operation still holds its own per-binding lock, spends its own grant "
            "and writes its own receipt. 0 (the default) re-checks on every operation, as a "
            "single send does; a positive value is an opt-in (the factory sets 300 once every "
            "host runs 0.35.3)."
        ),
    )
    send_writes_per_minute: int = Field(
        OUTBOX_MAX_WRITES_PER_MINUTE,
        json_schema_extra={"minimum": 1, "maximum": OUTBOX_MAX_WRITES_PER_MINUTE},
        description=(
            "The most outbox write requests (`bh work outbox send` and `send-approved`) started "
            "in any minute, counted across every command and hive on this host in the host-level "
            "write ledger. 1 to 80; 80 (the default) is GitHub's documented limit of 80 "
            "content-generating requests a minute, so a larger value is refused. There is no "
            "unpaced mode."
        ),
    )
    send_writes_per_hour: int = Field(
        OUTBOX_MAX_WRITES_PER_HOUR,
        json_schema_extra={"minimum": 1, "maximum": OUTBOX_MAX_WRITES_PER_HOUR},
        description=(
            "The most outbox write requests started in any rolling hour on this host, on the "
            "same terms; a batch whose next operation does not fit stops with `hourly_budget` "
            "and a re-run continues once the hour frees. 1 to 500; 500 (the default) is GitHub's "
            "documented limit of 500 content-generating requests an hour, so a larger value is "
            "refused."
        ),
    )

    @field_validator("send_writes_per_minute", "send_writes_per_hour")
    @classmethod
    def _github_write_limit(cls, value, info):
        per_minute = info.field_name == "send_writes_per_minute"
        bound = OUTBOX_MAX_WRITES_PER_MINUTE if per_minute else OUTBOX_MAX_WRITES_PER_HOUR
        window = "a minute" if per_minute else "an hour"
        if not 1 <= value <= bound:
            raise ValueError(
                f"{info.field_name} must be from 1 to {bound}: GitHub documents at most {bound} "
                f"content-generating requests {window} and warns that writing on while rate "
                "limited may get the integration banned (a safety limit: never clamped, and there "
                "is no unpaced mode)"
            )
        return value


#: The label dimensions the registry-derived projection may name (the registry's own axes).
INTAKE_LABEL_DIMENSIONS: tuple[str, ...] = (
    "intake",
    "delivery",
    "progress",
    "type",
    "priority",
    "component",
)
_LABEL_COLOR_RE = re.compile(r"[0-9a-fA-F]{6}")


class IntakeLabelOverride(_QuietSection):
    """One projected label's display override; every field is optional."""

    name: str | None = Field(None, description="The label name, replacing the derived one.")
    description: str | None = Field(None, description="The label description.")
    color: str | None = Field(None, description="Six hex digits, no leading `#`.")

    @field_validator("name", "description")
    @classmethod
    def _nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("an override name and description must not be blank when set")
        return value

    @field_validator("color")
    @classmethod
    def _hex_color(cls, value):
        if value is not None and not _LABEL_COLOR_RE.fullmatch(value):
            raise ValueError("an override color must be six hex digits")
        return value


#: The default bead type -> GitHub issue type map (the organization's default types: GitHub has
#: no ``Chore``, so a chore is a ``Task``).
INTAKE_ISSUE_TYPE_MAP = {"bug": "Bug", "feature": "Feature", "task": "Task", "chore": "Task"}
#: The default bead priority -> ``Priority`` issue-field option map.
INTAKE_PRIORITY_FIELD_MAP = {"P0": "Urgent", "P1": "High", "P2": "Medium", "P3": "Low", "P4": "Low"}
_PRIORITY_KEY_RE = re.compile(r"[Pp][0-4]")


def _trimmed_values(value: dict[str, str], key: str) -> dict[str, str]:
    for name, mapped in value.items():
        if (
            not name.strip()
            or name != name.strip()
            or not mapped.strip()
            or mapped != mapped.strip()
        ):
            raise ValueError(f"{key} keys and values must be non-empty and trimmed")
    return value


class IntakeIssueTypeConfig(_QuietSection):
    """``intake.external.labels.issue_type`` — the bead type onto the GitHub issue type.

    Drafted by `bh work labels sync` and the transition refresh beside the labels, approved in the
    same batch and sent with `--kind type`; only while the tracker plugin's
    ``write.issue_type.enabled`` is on (the one gate). An unmapped bead type is skipped with a
    note, never guessed.
    """

    map: dict[str, str] = Field(
        default_factory=lambda: dict(INTAKE_ISSUE_TYPE_MAP),
        description="Bead type -> issue type name the organization defines (default bug->Bug, "
        "feature->Feature, task->Task, chore->Task). Setting it replaces the whole map; a bead "
        "type it does not name is skipped with a note.",
    )

    @field_validator("map")
    @classmethod
    def _trimmed(cls, value):
        return _trimmed_values(value, "intake.external.labels.issue_type.map")


class IntakePriorityFieldConfig(_QuietSection):
    """``intake.external.labels.priority_field`` — the bead priority onto a single-select issue
    field (GitHub's ``Priority``).

    Drafted beside the labels like the type, sent with `--kind fields`; only while the tracker
    plugin's ``write.issue_fields.enabled`` is on. An unmapped priority is skipped with a note.
    """

    name: str = Field("Priority", description="The issue field the priority is written to.")
    map: dict[str, str] = Field(
        default_factory=lambda: dict(INTAKE_PRIORITY_FIELD_MAP),
        description="Bead priority (P0-P4) -> the field's option name (default P0->Urgent, "
        "P1->High, P2->Medium, P3->Low, P4->Low). Setting it replaces the whole map; a priority "
        "it does not name is skipped with a note.",
    )

    @field_validator("name")
    @classmethod
    def _name_trimmed(cls, value):
        if not value.strip() or value != value.strip():
            raise ValueError(
                "intake.external.labels.priority_field.name must be non-empty, trimmed"
            )
        return value

    @field_validator("map")
    @classmethod
    def _priority_keys(cls, value):
        if any(not _PRIORITY_KEY_RE.fullmatch(key) for key in value):
            raise ValueError("intake.external.labels.priority_field.map keys must be P0 to P4")
        if len({key.upper() for key in value}) != len(value):
            raise ValueError("intake.external.labels.priority_field.map names a priority twice")
        return _trimmed_values(value, "intake.external.labels.priority_field.map")


class IntakeLabelsConfig(_QuietSection):
    """``intake.external.labels`` — the registry-derived GitHub label projection (host-owned, off).

    Nothing here reads or writes a repository: it only shapes the label catalog the application
    derives from the registry. Writing it still needs ``plugins.tracker-github.read.labels`` /
    ``write.label_definitions`` and a per-use operator-approved grant, and the ``prefix`` must be
    listed in ``plugins.tracker-github.write.labels.owned_prefixes`` (checked where both are
    known, by `bh config validate`).
    """

    enabled: StrictBool = Field(
        False, description="Enable the label projection for external intake (default off)."
    )
    prefix: str = Field(
        "bh:",
        description="The namespace prefix of every projected label; must be one of "
        "`plugins.tracker-github.write.labels.owned_prefixes` when labels are written.",
    )
    project: list[str] = Field(
        default_factory=lambda: list(INTAKE_LABEL_DIMENSIONS),
        description="The registry dimensions projected as labels, in order (a subset of: "
        + ", ".join(INTAKE_LABEL_DIMENSIONS)
        + ").",
    )
    aliases: dict[str, str] = Field(
        default_factory=dict,
        description="Dimension -> display group, replacing the dimension name in a label.",
    )
    colors: dict[str, str] = Field(
        default_factory=dict,
        description="Dimension -> six hex digits (no `#`): the label color of that dimension.",
    )
    overrides: dict[str, IntakeLabelOverride] = Field(
        default_factory=dict,
        description="`dimension/value` -> name, description or color overriding one label.",
    )
    on_transition: StrictBool = Field(
        False, description="Reflect a state change onto the label at transition time (default off)."
    )
    issue_type: IntakeIssueTypeConfig = Field(default_factory=IntakeIssueTypeConfig)
    priority_field: IntakePriorityFieldConfig = Field(default_factory=IntakePriorityFieldConfig)

    @field_validator("prefix")
    @classmethod
    def _prefix_trimmed(cls, value):
        if not value or value != value.strip():
            raise ValueError("intake.external.labels.prefix must be non-empty and trimmed")
        return value

    @field_validator("project")
    @classmethod
    def _known_dimensions(cls, value):
        unknown = [d for d in value if d not in INTAKE_LABEL_DIMENSIONS]
        if unknown or len(set(value)) != len(value):
            raise ValueError(
                "intake.external.labels.project must be unique members of: "
                + ", ".join(INTAKE_LABEL_DIMENSIONS)
            )
        return value

    @model_validator(mode="after")
    def _keys_and_colors(self):
        for key, group in self.aliases.items():
            if key not in INTAKE_LABEL_DIMENSIONS:
                raise ValueError("intake.external.labels.aliases names an unknown dimension")
            if not group.strip() or group != group.strip():
                raise ValueError("intake.external.labels.aliases values must be non-empty, trimmed")
        for key, color in self.colors.items():
            if key not in INTAKE_LABEL_DIMENSIONS:
                raise ValueError("intake.external.labels.colors names an unknown dimension")
            if not _LABEL_COLOR_RE.fullmatch(color):
                raise ValueError("intake.external.labels.colors values must be six hex digits")
        for key in self.overrides:
            dimension, sep, value = key.partition("/")
            if not sep or not value.strip() or dimension not in INTAKE_LABEL_DIMENSIONS:
                raise ValueError(
                    "intake.external.labels.overrides keys must be `dimension/value` "
                    "with a known dimension"
                )
        return self


class IntakeExternalConfig(_QuietSection):
    """``intake.external`` — external issue intake (host-owned; everything off).

    Off unless configured: with ``enabled`` false `bh work import` refuses and the intake port is
    the null one. Nothing here binds a tracker, holds a credential, a grant or an approval, and no
    key can enable or pre-approve a tracker write: a write is only ever the operator's, per record.
    """

    enabled: StrictBool = Field(
        False,
        description="Enable external issue intake: `bh work import` and `discover` (default off).",
    )
    default_type: Literal["bug", "feature", "chore"] = Field(
        "bug", description="The issue type of an imported report."
    )
    discovery: IntakeDiscoveryConfig = Field(default_factory=IntakeDiscoveryConfig)
    completion_policy: Literal["close-on-merge", "close-on-release"] = Field(
        "close-on-merge",
        description=(
            "Which delivery milestone completes a linked report: `close-on-merge` closes it once "
            "the work merged (and its record, if any, settled); `close-on-release` keeps it open "
            "and held until the release is verified."
        ),
    )
    milestones: IntakeMilestonesConfig = Field(default_factory=IntakeMilestonesConfig)
    outbox: IntakeOutboxConfig = Field(default_factory=IntakeOutboxConfig)
    comments: IntakeCommentsConfig = Field(default_factory=IntakeCommentsConfig)
    needs_info: IntakeNeedsInfoConfig = Field(default_factory=IntakeNeedsInfoConfig)
    labels: IntakeLabelsConfig = Field(default_factory=IntakeLabelsConfig)


class IntakeConfig(_QuietSection):
    """``intake`` — the intake module's host-owned settings."""

    external: IntakeExternalConfig = Field(default_factory=IntakeExternalConfig)


class TrackerSyncConfig(_QuietSection):
    """``tracker_sync`` — the tracker pull of `bh hive remote sync` (host-owned, off)."""

    commit_after_pull: StrictBool = Field(
        False,
        description=(
            "After a successful pull from the tracker, `dolt commit` the imported rows so they "
            "do not sit in the store's Dolt working set (bh-cm4er). Default off: the pull leaves "
            "them uncommitted, and the report counts and warns about them."
        ),
    )
    overlap_repull: StrictBool = Field(
        False,
        description=(
            "After the incremental pull, re-pull every issue the bound tracker adapter reports "
            "since bh's own inclusive checkpoint, so an edit bd's end-of-sync last_sync skips "
            "still lands (bh-clqa5). Needs the hive's tracker adapter bound with issues.read "
            "enabled. Default off: only bd's incremental pull runs."
        ),
    )


# ---- plugins / plugin_kernel (plugin-kernel-v1-adr.md section 6) -----------------

PLUGIN_ID_RE = re.compile(r"[a-z][a-z0-9-]*")
_CAPABILITY_KEY_RE = re.compile(r"[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+@[1-9][0-9]*")


class PluginsConfig(_QuietSection):
    """``plugins.<plugin_id>`` — the canonical plugin-owned namespaces.

    Built-in fragments are validated against their published models; an unknown plugin id is
    retained as opaque, inactive data (the published schema's policy), never activated by being
    present. Each field's persisted key is its plugin id (the alias); absent = today's behaviour.
    """

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    herdr: HerdrConfig | None = Field(None, description="Canonical namespace of `herdr`.")
    hitch: HitchConfig | None = Field(None, description="Canonical namespace of `hitch`.")
    observaloop: ObservaloopConfig | None = Field(
        None, description="Canonical namespace of `observaloop`."
    )
    orca: OrcaConfig | None = Field(None, description="Canonical namespace of `orca`.")
    repowise: RepowiseConfig | None = Field(None, description="Canonical namespace of `repowise`.")
    tracker_github: TrackerGithubConfig | None = Field(
        None,
        alias="tracker-github",
        description="The GitHub tracker adapter plugin (host-owned; every switch off).",
    )
    beadlog_xtdb: BeadlogXtdbConfig | None = Field(
        None,
        alias="beadlog-xtdb",
        description="The XTDB BeadLog store plugin (host-owned; off by default).",
    )


#: Ids core owns: every built-in namespace above, plus the built-in manifest with none. A
#: third-party plugin owns none of them, and no per-hive ``plugins`` block may name one.
RESERVED_PLUGIN_IDS: frozenset[str] = frozenset(
    {info.alias or name for name, info in PluginsConfig.model_fields.items()}
)

#: Value-free statement of the per-hive key rule, for diagnostics.
HIVE_PLUGINS_HINT = (
    "managed_repos[].plugins keys must be third-party plugin ids (lowercase letters, digits and "
    "'-'); a built-in plugin keeps its own settings keys"
)


def _third_party_plugin_keys(schema: dict[str, Any]) -> None:
    """State the per-hive ``plugins`` key rule in the published JSON Schema, as the validator
    enforces it. Stated from the field's first release: adding it later would narrow it."""
    for branch in schema["anyOf"]:
        if branch.get("type") == "object":
            branch["propertyNames"] = {
                "pattern": f"^{PLUGIN_ID_RE.pattern}$",
                "not": {"enum": sorted(RESERVED_PLUGIN_IDS)},
            }


class PluginKernelSection(_QuietSection):
    """``plugin_kernel`` — core-owned discovery policy, enablement and owner selection.

    The shape :func:`beadhive.kernel.plugins.parse_kernel_config` accepts, checked here without
    importing the kernel. Messages never repeat a key or value.
    """

    enabled: dict[str, StrictBool] = Field(
        default_factory=dict,
        description="Per-plugin enablement override (plugin id -> boolean); `false` always wins.",
    )
    capability_owners: dict[str, str] = Field(
        default_factory=dict,
        description="Selected owner per capability (`capability.id@MAJOR` -> plugin id).",
    )
    allow_external_entry_points: StrictBool = Field(
        False, description="Discover third-party entry-point manifests (default off)."
    )

    @field_validator("enabled")
    @classmethod
    def _plugin_id_keys(cls, value):
        if any(not PLUGIN_ID_RE.fullmatch(key) for key in value):
            raise ValueError("plugin_kernel.enabled keys must be plugin ids")
        return value

    @field_validator("capability_owners")
    @classmethod
    def _owner_rows(cls, value):
        for key, owner in value.items():
            if not _CAPABILITY_KEY_RE.fullmatch(key) or not PLUGIN_ID_RE.fullmatch(owner):
                raise ValueError(
                    "plugin_kernel.capability_owners must map capability.id@MAJOR to a plugin id"
                )
        return value


# ---- managed_repos -------------------------------------------------------------


class FrameHivePolicy(_Section):
    """Canonical fleet-owned frame admission policy for one managed hive."""

    config_revision: str = Field(min_length=1, strict=True)
    requires: dict[str, str | int | list[str]] = Field(default_factory=dict)
    evict_after_s: float = Field(gt=0, allow_inf_nan=False)

    @field_validator("requires", mode="before")
    @classmethod
    def valid_raw_requirements(cls, value):
        if not isinstance(value, dict):
            raise ValueError("frame capability requirements must be a mapping")
        for key, item in value.items():
            if key == "max_sessions":
                valid = type(item) is int and item > 0
            elif key in {"isolation", "trust_zone", "arch", "harness"}:
                valid = type(item) is str and bool(item)
            elif key == "harnesses":
                valid = type(item) is list and all(type(part) is str and part for part in item)
            else:
                valid = False
            if not valid:
                raise ValueError("invalid frame capability requirement")
        return value

    @field_validator("evict_after_s", mode="before")
    @classmethod
    def valid_raw_eviction(cls, value):
        if type(value) not in (int, float):
            raise ValueError("frame eviction duration must be a number")
        return value

    @field_validator("config_revision")
    @classmethod
    def valid_revision(cls, value):
        if value != value.strip():
            raise ValueError("frame policy revision must be trimmed")
        return value


# ---- managed_repos[*].stores (bh-lniwf.2) ---------------------------------------
# Optional per-repository bead stores: docs/design/two-store-scope-adr.md. Absent = today's one
# implicit store at the checkout's .beads, byte-for-byte. A store NAMES a remote descriptor
# (bh-b1scz's `dolt-remote-descriptor/v1`, declared per hive as `managed_repos[*].dolt_remote`)
# and never embeds a URL, credential or transport detail; `git-origin` is reserved for "ride the
# code origin's refs/dolt/data". (Not `origin`: that is the descriptor's own default NAME.)

STORE_SCOPES: tuple[str, ...] = ("internal", "public")
GIT_ORIGIN_REMOTE = "git-origin"
_STORE_PREFIX_RE = re.compile(r"[a-z][a-z0-9-]*")
_REMOTE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SYNC_FOR_AUTHORITY: dict[str, frozenset[str]] = {
    "local": frozenset({"push-pull", "none"}),
    "remote": frozenset({"pull-only", "none"}),
}

#: The known-adapter table (tracker-adapter-plugin-adr.md section 4, B6): adapter plugin id ->
#: the ``stores.<scope>.source`` it serves. A CLOSED static table, exactly as ``source`` is a
#: closed ``Literal``: config load may not consult plugin discovery, so a new adapter id is a
#: schema release. Drift-tested against the built-in manifests once the adapter package ships.
KNOWN_TRACKER_ADAPTERS: Mapping[str, str] = types.MappingProxyType(
    {"tracker-github": "github-issues"}
)
_ADAPTER_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,63}")
_ADAPTER_SHAPE_MESSAGE = (
    "adapter must be a plugin id (lowercase letters, digits and hyphens, at most 64 characters)"
)

#: Store models never repeat an input value in a ValidationError: ``store_target`` embeds
#: ``str(ValidationError)`` in ``StoreConfigInvalid``, and a pasted token must not be printed.
#: The setting must be on the model that is VALIDATED (``ManagedRepoStores``), so both carry it.
_STORE_MODEL_CONFIG = ConfigDict(extra="forbid", hide_input_in_errors=True)


class StoreDescriptor(_Section):
    """One bead store of a managed repository (``managed_repos[*].stores.<scope>``)."""

    model_config = _STORE_MODEL_CONFIG

    prefix: str | None = Field(
        None,
        description="Bead-id prefix of this store. Unique across every managed store. "
        "`internal` defaults to (and must equal) the hive `prefix`; required for `public`.",
    )
    path: str | None = Field(
        None,
        description="Detached store root holding `.beads/` (absolute or `~`). `internal`: "
        "absent = the checkout's own `.beads`; `public`: required, outside the checkout.",
    )
    remote: str | None = Field(
        None,
        description="Name of the store's HQ Dolt remote descriptor, never a URL or credential: "
        "`internal` names the hive's `dolt_remote` (bh-b1scz); `public` names its own nested "
        "`dolt_remote`. `git-origin` is reserved for the code origin's refs/dolt/data.",
    )
    dolt_remote: DoltRemoteDescriptor | None = Field(
        None,
        description="The store's own `dolt-remote-descriptor/v1` (bh-rz379). Public stores "
        "only: the internal store's descriptor is the hive's `dolt_remote`. `remote` names it "
        "and defaults to its `name`.",
    )
    authority: Literal["local", "remote"] | None = Field(
        None,
        description="Who is canonical: `local` (this store; internal) or `remote` (the "
        "external system, e.g. GitHub; public).",
    )
    sync: Literal["push-pull", "pull-only", "none"] | None = Field(
        None,
        description="Sync direction. `local` authority allows push-pull|none; `remote` "
        "authority allows pull-only|none.",
    )
    source: Literal["github-issues"] | None = Field(
        None, description="Projection source of a `public` store; forbidden on `internal`."
    )
    dispatch: bool | None = Field(
        None,
        description="Whether the store may issue operational work. Only `internal` may; a "
        "public store set to true is rejected.",
    )
    adapter: str | None = Field(
        None,
        description="Plugin id of the tracker adapter serving this store (public only; requires "
        "`source`). Fleet-owned intent: it never enables a plugin, a read or a write. Never a "
        "URL, repository or credential. Absent = unbound (today's behaviour).",
    )

    @field_validator("adapter")
    @classmethod
    def _adapter_is_a_plugin_id(cls, value):
        # R2. The value is deliberately NOT echoed: anything not shaped like a plugin id might
        # be a pasted secret.
        if value is not None and not _ADAPTER_ID_RE.fullmatch(value):
            raise ValueError(_ADAPTER_SHAPE_MESSAGE)
        return value

    @field_validator("prefix")
    @classmethod
    def _valid_prefix(cls, value):
        if value is not None and not _STORE_PREFIX_RE.fullmatch(value):
            raise ValueError(
                f"store prefix {value!r} must start with a lowercase letter and contain only "
                "lowercase letters, digits and hyphens"
            )
        return value

    @field_validator("path")
    @classmethod
    def _valid_path(cls, value):
        if value is not None and not (value.startswith("/") or value.startswith("~")):
            raise ValueError(f"store path {value!r} must be absolute or start with ~")
        return value

    @field_validator("remote")
    @classmethod
    def _valid_remote(cls, value):
        if value is None:
            return value
        if "://" in value or "@" in value or ":" in value:
            raise ValueError(
                f"store remote {value!r} must name an HQ remote descriptor, not embed a URL, "
                "host or credential — declare the URL on the descriptor (bh-b1scz)"
            )
        if not _REMOTE_NAME_RE.fullmatch(value):
            raise ValueError(f"store remote {value!r} is not a valid descriptor name")
        return value

    @model_validator(mode="after")
    def _remote_names_the_nested_descriptor(self):
        """A nested descriptor is what ``remote`` names: default the name from it, and refuse a
        store that names one remote while nesting another, or nests the reserved code origin."""
        nested = self.dolt_remote
        if nested is None:
            return self
        if nested.name == GIT_ORIGIN_REMOTE:
            raise ValueError(
                f"store dolt_remote.name {GIT_ORIGIN_REMOTE!r} is reserved for the code origin's "
                "refs/dolt/data — name the descriptor something else"
            )
        if self.remote is None:
            self.remote = nested.name
        elif self.remote != nested.name:
            raise ValueError(
                f"store remote {self.remote!r} does not name its nested dolt_remote {nested.name!r}"
            )
        return self

    def effective_authority(self, scope: str) -> str:
        return self.authority or ("local" if scope == "internal" else "remote")

    def effective_sync(self, scope: str) -> str:
        if self.sync:
            return self.sync
        return "push-pull" if self.effective_authority(scope) == "local" else "pull-only"


class ManagedRepoStores(_Section):
    """``managed_repos[*].stores`` — the explicit internal/public store pair (bh-lniwf.2)."""

    model_config = _STORE_MODEL_CONFIG

    internal: StoreDescriptor | None = Field(
        None, description="The private, operational store (required when `stores` is set)."
    )
    public: StoreDescriptor | None = Field(
        None, description="The optional public projection store (explicit access only)."
    )

    @model_validator(mode="after")
    def _coherent(self):
        problems = store_pair_problems(self)
        if problems:
            raise ValueError("; ".join(problems))
        return self


def store_pair_problems(stores: ManagedRepoStores) -> list[str]:
    """Every per-repository store rule (two-store ADR sections 2-4), as messages."""
    problems: list[str] = []
    internal, public = stores.internal, stores.public
    if internal is None:
        return [
            "stores.internal is required when `stores` is declared — the operational store "
            "must be named, never inferred"
        ]
    for scope, store in (("internal", internal), ("public", public)):
        if store is None:
            continue
        authority = store.effective_authority(scope)
        sync = store.effective_sync(scope)
        if sync not in _SYNC_FOR_AUTHORITY[authority]:
            allowed = "|".join(sorted(_SYNC_FOR_AUTHORITY[authority]))
            problems.append(
                f"stores.{scope}: sync={sync!r} is invalid with authority={authority!r} "
                f"(allowed: {allowed})"
            )
    if internal.effective_authority("internal") != "local":
        problems.append("stores.internal: authority must be 'local' (bh writes it)")
    if internal.path is not None:
        problems.append(
            "stores.internal: path is not supported — the internal store stays at the "
            "checkout's .beads (two-store ADR section 11)"
        )
    if internal.source is not None:
        problems.append("stores.internal: source is only valid on a public store")
    if internal.dispatch is False:
        problems.append("stores.internal: dispatch cannot be false — it is the operational store")
    if internal.dolt_remote is not None:
        problems.append(
            "stores.internal: dolt_remote is not supported — the internal store's descriptor is "
            "the hive's own `dolt_remote` (bh-b1scz); name it with stores.internal.remote"
        )
    if public is not None:
        if not public.prefix:
            problems.append("stores.public: prefix is required")
        if not public.path:
            problems.append("stores.public: path is required (a detached store root)")
        if public.effective_authority("public") != "remote":
            problems.append(
                "stores.public: authority must be 'remote' (GitHub is authoritative for the "
                "projection; sync is pull-only)"
            )
        if public.dispatch:
            problems.append(
                "stores.public: dispatch cannot be true — a public store is never operational"
            )
        if internal.prefix and public.prefix == internal.prefix:
            problems.append("stores: internal and public must use different prefixes")
        if internal.remote is not None and internal.remote == public.remote:
            problems.append("stores: internal and public must name different remotes")
        if public.remote not in (None, GIT_ORIGIN_REMOTE) and public.dolt_remote is None:
            problems.append(
                f"stores.public: remote {public.remote!r} has no descriptor — a public store "
                "declares its own `dolt_remote` (or names 'git-origin'); it never borrows the "
                "hive's internal descriptor"
            )
        if internal.remote == GIT_ORIGIN_REMOTE:
            problems.append(
                "stores.internal: remote cannot be 'git-origin' when a public store exists — that "
                "would publish private beads on the code origin's refs/dolt/data"
            )
    for scope, store in (("internal", internal), ("public", public)):
        if store is not None:
            problems += adapter_problems(scope, store.adapter, store.source)
    return problems


def adapter_problems(
    scope: str,
    adapter: str | None,
    source: str | None,
    known: Mapping[str, str] = KNOWN_TRACKER_ADAPTERS,
) -> list[str]:
    """The document-only binding rules R1, R3, R4 and R5 for one store's ``adapter``
    (tracker-adapter-plugin-adr.md section 4); empty when it is unset. R2, the shape, is the
    field validator. Pure: no discovery, environment, network or plugin import. Only an id that
    already passed the R2 shape is ever repeated."""
    if adapter is None:
        return []
    if scope != "public":
        return [f"stores.{scope}: adapter is only valid on a public store"]
    if adapter not in known:
        return [
            f"stores.{scope}: unknown tracker adapter {adapter!r} — known adapters: "
            f"{', '.join(sorted(known))}"
        ]
    if source is None:
        return [
            f"stores.{scope}: adapter {adapter!r} needs `source: {known[adapter]}` — a bound "
            "store must name the tracker it mirrors"
        ]
    if source != known[adapter]:
        return [
            f"stores.{scope}: adapter {adapter!r} serves source {known[adapter]!r}, not {source!r}"
        ]
    return []


#: Why a hive is local-only (bh-sj2bf, docs/design/local-only-hives.md R1). The members are
#: frozen once published: the additive contract gate compares enum members exactly.
LOCAL_ONLY_REASONS = ("push-denied", "opt-in", "external", "migrated")


class LocalOnlyMarker(_Section):
    """``managed_repos[*].local_only`` — the hive's bead database exists only on its owning host.

    Presence is the flag: there is no ``enabled: false`` form, and clearing it deletes the key.
    Absent is today's replicated behaviour."""

    owner_host: str = Field(
        ...,
        description="The owning host's host_id (host.yaml); the only host that may lease, claim "
        "or onboard this hive.",
    )
    reason: Literal["push-denied", "opt-in", "external", "migrated"] = Field(
        ...,
        description="Why the hive is local-only: `push-denied` (no push access at onboard), "
        "`opt-in` (explicit --local-only), `external` (an external hive never replicates) or "
        "`migrated` (an existing unpublished registration recorded by `bh hive repair "
        "--local-only`).",
    )

    @field_validator("owner_host")
    @classmethod
    def _owner_host_trimmed(cls, v: str) -> str:
        if not v or v != v.strip():
            raise ValueError("local_only.owner_host must be a non-empty trimmed host_id")
        return v


class ManagedRepoEntry(_Section):
    """One entry in ``managed_repos`` — a hive `bh hive init` maintains, with optional
    per-hive overrides of the sections above."""

    # Validated standalone (hq_hive_policy), so it is a validation ROOT for the stores block:
    # without this its str(ValidationError) repeats a stores value (see _STORE_MODEL_CONFIG).
    model_config = _STORE_MODEL_CONFIG

    provider: str = Field("", description="Repo-group path (auth/fetch mechanism label).")
    org: str = Field("", description="Org/account the repo belongs to.")
    repo: str = Field("", description="Repo name.")
    prefix: str = Field("", description="Short stable bead-id prefix for this hive.")
    frame_policy: FrameHivePolicy | None = Field(
        None, description="Explicit fleet-owned frame requirements for this hive."
    )
    kind: Literal["org-native", "personal", "prototype", "fork", "external", "hq"] | None = Field(
        None,
        description="Hive kind; forks also carry `upstream`. `hq` marks the Factory HQ "
        "singleton store (registry.HQ_KIND) — not a hive, and excluded from hive-level "
        "operations; it is written by `bh hq init`, not by `bh hive init`.",
    )
    furnish: Literal["full", "none"] | None = Field(
        None,
        description="Declared footprint: `full` (tracked scaffolding + scaffold commit) or "
        "`none` (zero-footprint: local-only .beads, nothing committed). Absent infers from "
        "`kind` — forks/external were never furnished, everything else was (registry.furnish_of).",
    )
    upstream: str | None = Field(None, description='Upstream "owner/name" for a fork kind.')
    project_id: str | None = Field(
        None,
        description="The hive's bead-store project id, recorded when `hive.adopt_existing` read "
        "it from the store, so a fresh host can verify it attached the right database.",
    )
    contribution: Literal["pull"] | None = Field(
        None,
        description="Marks a hive as a Contribution-plane target. Today only `pull` "
        "(upstream is a read rail; nothing yet consumes it as a push/PR target).",
    )

    @field_validator("plugins")
    @classmethod
    def _third_party_plugin_ids(cls, value):
        if value is not None and any(
            not PLUGIN_ID_RE.fullmatch(key) or key in RESERVED_PLUGIN_IDS for key in value
        ):
            raise ValueError(HIVE_PLUGINS_HINT)
        return value

    @field_validator("kind", "furnish", "contribution", mode="before")
    @classmethod
    def _empty_string_is_unset(cls, v):
        """`kind: ""` means "unset" to every reader — they all do
        `str(entry.get("kind", ""))` and compare against known values, so an empty string
        already behaves as absent at runtime. Normalize it here rather than admitting `""` as
        a Literal member, so the schema agrees with the runtime without widening the type."""
        return None if v == "" else v

    worktree_init: list[WorktreeInitRule] = Field(
        default_factory=list, description="Extra init rules appended after the global ones."
    )
    toolchain: str | list[str] | None = Field(
        None, description="Per-hive declared toolchain name(s) (overrides worktrees.toolchain)."
    )
    toolchains: dict[str, dict[str, str]] | None = Field(
        None, description="Per-hive toolchain registry overrides."
    )
    harness: Literal["claude", "opencode"] | None = Field(
        None, description="Per-hive harness override (overrides top-level `harness`)."
    )
    work: WorkConfig | None = Field(None, description="Per-hive `work` section override.")
    release: ReleaseConfig | None = Field(None, description="Per-hive `release` section override.")
    claude: ClaudeConfig | None = Field(None, description="Per-hive `claude` section override.")
    observaloop: ObservaloopConfig | None = Field(
        None, description="Per-hive `observaloop` section override."
    )
    orca: OrcaConfig | None = Field(None, description="Per-hive `orca` section override.")
    repowise: RepowiseConfig | None = Field(
        None, description="Per-hive `repowise` section override."
    )
    hitch: HitchConfig | None = Field(None, description="Per-hive `hitch` section override.")
    herdr: HerdrConfig | None = Field(None, description="Per-hive `herdr` section override.")
    hive: HivePolicyOverride | None = Field(
        None,
        description="Per-hive override of the off-primary write policy, its readiness "
        "warning and batch bead sync (`write_policy`, `readiness_warning`, `sync`).",
    )
    plugins: dict[str, dict[str, Any]] | None = Field(
        None,
        description="Per-hive settings of third-party plugins, `plugins.<plugin_id>`, merged "
        "over the top-level block (the hive value wins). Settings never enable a plugin. Built-in "
        "plugin ids are refused. No secrets. Absent = the top-level block alone.",
        json_schema_extra=_third_party_plugin_keys,
    )
    dolt_remote: DoltRemoteDescriptor | None = Field(
        None,
        description="HQ-declared desired Dolt remote (dolt-remote-descriptor/v1); absent keeps "
        "today's Git-origin behaviour.",
    )
    stores: ManagedRepoStores | None = Field(
        None,
        description="Optional explicit internal/public bead stores (bh-lniwf.2). Absent = the "
        "one implicit store at the checkout's .beads (today's behavior).",
    )
    local_only: LocalOnlyMarker | None = Field(
        None,
        description="Marks a hive whose bead database exists only on its owning host (never "
        "published). Absent = replicated (today's behavior). Refused alongside `dolt_remote` "
        "or `stores`.",
    )

    @model_validator(mode="after")
    def _local_only_is_unreplicated(self):
        """An HQ-declared remote (or explicit store set) is already replicated, so it cannot
        also be local-only to one host (bh-sj2bf)."""
        if self.local_only is not None and (
            self.dolt_remote is not None or self.stores is not None
        ):
            raise ValueError(
                "local_only cannot be combined with dolt_remote or stores — an HQ-declared "
                "remote is already replicated"
            )
        return self

    @model_validator(mode="after")
    def _internal_prefix_is_hive_prefix(self):
        internal = self.stores.internal if self.stores is not None else None
        if internal is not None and internal.prefix and self.prefix:
            if internal.prefix != self.prefix:
                raise ValueError(
                    f"stores.internal.prefix {internal.prefix!r} must equal the hive prefix "
                    f"{self.prefix!r} — the internal store keeps the hive's ids"
                )
        return self

    @model_validator(mode="after")
    def _internal_remote_is_hive_descriptor(self):
        """The internal store's descriptor IS the hive's ``dolt_remote`` (bh-rz379): when both
        are declared, ``stores.internal.remote`` must name it, and a public store may not."""
        internal = self.stores.internal if self.stores is not None else None
        if internal is None or self.dolt_remote is None:
            return self
        hive_name = self.dolt_remote.name
        if internal.remote is not None and internal.remote != hive_name:
            raise ValueError(
                f"stores.internal.remote {internal.remote!r} must name the hive dolt_remote "
                f"{hive_name!r} — the hive descriptor is the internal store's remote"
            )
        public = self.stores.public
        if public is not None and public.remote == hive_name:
            raise ValueError(
                f"stores.public.remote {hive_name!r} names the hive's internal descriptor — "
                "a public store declares its own dolt_remote"
            )
        return self


# ---- top level ------------------------------------------------------------------


def _declared_dolt_remotes(entry: ManagedRepoEntry) -> list[DoltRemoteDescriptor]:
    """Every descriptor one hive declares: the hive's own (its internal store) and each store's
    nested one (bh-rz379). One location per database holds across all of them."""
    found = [entry.dolt_remote] if entry.dolt_remote is not None else []
    if entry.stores is not None:
        for scope in STORE_SCOPES:
            store = getattr(entry.stores, scope)
            if store is not None and store.dolt_remote is not None:
                found.append(store.dolt_remote)
    return found


def fleet_store_problems(entries: Sequence[ManagedRepoEntry]) -> list[str]:
    """Cross-entry store collisions, as messages (two-store ADR section 4)."""
    problems: list[str] = []
    hive_prefixes: dict[str, str] = {}
    for entry in entries:
        if entry.prefix:
            hive_prefixes.setdefault(entry.prefix, f"{entry.org}/{entry.repo}")
    claimed: dict[str, str] = {}
    paths: dict[str, str] = {}
    remotes: dict[str, str] = {}
    for entry in entries:
        if entry.stores is None:
            continue
        hive = f"{entry.org}/{entry.repo}"
        for scope in STORE_SCOPES:
            store = getattr(entry.stores, scope)
            if store is None:
                continue
            label = f"{hive} stores.{scope}"
            if scope == "public" and store.prefix:
                owner = hive_prefixes.get(store.prefix) or claimed.get(store.prefix)
                if owner:
                    problems.append(f"{label}: prefix {store.prefix!r} is already used by {owner}")
                claimed[store.prefix] = label
            if store.path:
                key = os.path.normpath(os.path.expanduser(store.path))
                if key in paths:
                    problems.append(f"{label}: path {store.path!r} is already used by {paths[key]}")
                paths[key] = label
            if store.remote and store.remote != GIT_ORIGIN_REMOTE:
                if store.remote in remotes:
                    problems.append(
                        f"{label}: remote {store.remote!r} is already used by "
                        f"{remotes[store.remote]} — each store needs its own remote path"
                    )
                remotes[store.remote] = label
    return problems


class LegacyBeadsConfig(BaseModel):
    """Legacy top-level Beads section with one live selector and opaque extensions."""

    model_config = ConfigDict(extra="allow")

    engine: Literal["bd"] | None = Field(
        None,
        description="Installed Beads engine; absent, null, or empty selects bd.",
    )

    @field_validator("engine", mode="before")
    @classmethod
    def _empty_engine_is_default(cls, value):
        return None if value == "" else value


class BeadhiveConfig(BaseSettings):
    """The bh config schema: ~/.beadhive/config.yaml, validated + discoverable.

    A validation + schema layer only — the ~40 getters in :mod:`beadhive.config` keep reading
    the ruamel ``CommentedMap`` directly and own the actual read/write path. This model is for
    checking a loaded config's shape (bh-5cgm.2) and dumping it for discovery (bh-5cgm.4).
    """

    model_config = SettingsConfigDict(
        env_prefix="BH_",
        env_nested_delimiter="__",
        extra="forbid",
        nested_model_default_partial_update=True,
        # The validation root of every daemon/bootstrap call site that formats the error
        # (`str(exc)`), so no config value — a pasted token anywhere — is repeated. Structured
        # renderers (`validate_config`, resolution) read `msg`/`loc` and are unaffected.
        hide_input_in_errors=True,
    )

    schema_version: int = Field(
        SCHEMA_VERSION, description="Config schema version this file was written for."
    )
    beads: LegacyBeadsConfig | None = Field(
        None, description="Legacy Beads settings with a validated engine selector."
    )
    delimiter: str = Field(":", description="Label delimiter.")
    providers: list[str] = Field(
        default_factory=lambda: ["github", "gitlab", "gitea"],
        description="Recognized provider labels (git-workspace auth/fetch mechanisms).",
    )
    orgs: dict[str, OrgEntry] = Field(
        default_factory=dict, description="org (full name) -> {code, policy}."
    )
    exclude: ExcludeConfig = Field(default_factory=ExcludeConfig)
    dimensions: dict[str, DimensionConfig] = Field(
        default_factory=dict, description="Non-identity label dimensions (orthogonal axes)."
    )
    dolt: DoltConfig = Field(default_factory=DoltConfig)
    git_workspace: GitWorkspaceConfig = Field(default_factory=GitWorkspaceConfig)
    log: LogConfig = Field(default_factory=LogConfig)
    doctor: DoctorConfig = Field(default_factory=DoctorConfig)
    passthrough: PassthroughConfig = Field(default_factory=PassthroughConfig)
    otel: OtelConfig = Field(default_factory=OtelConfig)
    observaloop: ObservaloopConfig = Field(default_factory=ObservaloopConfig)
    worktrees: WorktreesConfig = Field(default_factory=WorktreesConfig)
    harness: Literal["claude", "opencode"] = Field(
        "claude",
        description="Agent harness `bh role <seat>` execs: claude | opencode. BH_HARNESS wins.",
    )
    work: WorkConfig = Field(default_factory=WorkConfig)
    hq: HqConfig = Field(default_factory=HqConfig)
    host: HostConfig = Field(default_factory=HostConfig)
    hive: HiveConfig = Field(default_factory=HiveConfig)
    release: ReleaseConfig = Field(default_factory=ReleaseConfig)
    claude: ClaudeConfig = Field(default_factory=ClaudeConfig)
    archive: ArchiveConfig = Field(default_factory=ArchiveConfig)
    backup: BackupConfig = Field(default_factory=BackupConfig)
    alerts: AlertsConfig = Field(default_factory=AlertsConfig)
    metadata: MetadataConfig = Field(default_factory=MetadataConfig)
    orca: OrcaConfig = Field(default_factory=OrcaConfig)
    repowise: RepowiseConfig = Field(default_factory=RepowiseConfig)
    hitch: HitchConfig = Field(default_factory=HitchConfig)
    herdr: HerdrConfig = Field(default_factory=HerdrConfig)
    backfill: BackfillConfig | None = Field(
        None,
        description="Backfill engine settings (host-owned, opt-in judge). Absent = deterministic "
        "only.",
    )
    intake: IntakeConfig | None = Field(
        None,
        description="External issue intake (host-owned, every switch off). Absent = intake off.",
    )
    tracker_sync: TrackerSyncConfig | None = Field(
        None,
        description="`bh hive remote sync` tracker pull settings (host-owned, off). Absent = "
        "the pull leaves its rows uncommitted.",
    )
    plugins: PluginsConfig | None = Field(
        None,
        description="Canonical plugin-owned namespaces `plugins.<plugin_id>`. Built-in fragments "
        "are validated; an unknown id is kept as opaque inactive data. Absent = today.",
    )
    plugin_kernel: PluginKernelSection | None = Field(
        None,
        description="Core-owned plugin discovery policy: enablement overrides, capability owner "
        "selection, external entry points. Absent = the kernel defaults.",
    )
    managed_repos: list[ManagedRepoEntry] = Field(
        default_factory=list, description="Managed hives — maintained by `bh hive init`."
    )

    @field_validator("managed_repos")
    @classmethod
    def _distinct_dolt_remote_locations(cls, value):
        """Each object-store database needs its own path (ADR "One location per database")."""
        seen: set[str] = set()
        for repo in value:
            for descriptor in _declared_dolt_remotes(repo):
                location = dolt_remote_location(descriptor.url)
                if location is None:
                    continue
                if location in seen:
                    raise _dolt_remote_error(
                        "dolt_remote_path_shared",
                        "two managed stores declare the same Dolt remote location",
                    )
                seen.add(location)
        return value

    @model_validator(mode="after")
    def _store_references(self):
        """Fleet-wide store uniqueness (bh-lniwf.2): every store-declared prefix is unique
        across EVERY managed store (hive prefixes included), and every detached path and every
        non-`git-origin` remote name is unique. Legacy entries without `stores` are untouched, so
        a pre-existing hive-prefix collision is still only reported, never newly rejected."""
        errors = fleet_store_problems(self.managed_repos)
        if errors:
            raise ValueError("; ".join(errors))
        return self

    @model_validator(mode="after")
    def _label_projection_prefix_is_owned(self):
        """``intake.external.labels.prefix`` must be an owned label namespace whenever the label
        projection is on and the tracker plugin may write labels (``write.labels.enabled`` or
        ``write.label_definitions.enabled``): Beadhive never writes a label it does not own."""
        labels = self.intake.external.labels if self.intake is not None else None
        github = self.plugins.tracker_github if self.plugins is not None else None
        if labels is None or github is None or not labels.enabled:
            return self
        write = github.write
        if not (write.labels.enabled or write.label_definitions.enabled):
            return self
        if not any(labels.prefix.startswith(owned) for owned in write.labels.owned_prefixes):
            raise ValueError(
                "intake.external.labels.prefix is not covered by "
                "plugins.tracker-github.write.labels.owned_prefixes (list the prefix there: "
                "a label write only touches owned labels)"
            )
        return self

    @model_validator(mode="after")
    def _gate_references(self):
        """Unknown subset or key names in `work.gate`, checked on the EFFECTIVE view: the
        global section alone, then each hive layered over it the way the readers layer it
        (profiles and subsets per name, the attest key list replaced whole)."""
        glob = self.work
        errors = gate_reference_errors(
            glob.gate.profiles, glob.gate.subsets, [key.name for key in glob.attest.keys]
        )
        for repo in self.managed_repos:
            hive = repo.work
            if hive is None:
                continue
            keys = hive.attest.keys if "keys" in hive.attest.model_fields_set else glob.attest.keys
            hive_errors = gate_reference_errors(
                {**glob.gate.profiles, **hive.gate.profiles},
                {**glob.gate.subsets, **hive.gate.subsets},
                [key.name for key in keys],
            )
            label = repo.prefix or repo.repo or "?"
            errors += [f"hive {label}: {error}" for error in hive_errors if error not in errors]
        if errors:
            raise ValueError("; ".join(errors))
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ):
        """BH_* env vars win over the constructor value (the already-loaded ruamel config
        data — `BeadhiveConfig(**loaded_dict)`), matching the standing env > file > default
        precedence used everywhere else in this codebase (``config._env``, ``work_value``,
        …). Swaps the library's default init-first ordering; dotenv/secrets stay lowest."""
        # ``BH_WORKTREES`` is a transport-only scalar override consumed by
        # ``config.worktrees_root()``.  It must not also be interpreted by this settings model
        # as the structured ``worktrees`` section merely because it shares the ``BH_`` prefix:
        # pydantic then attempts to JSON-decode a filesystem path.  Filter only that runtime
        # alias from this source; ``config._Env`` continues to read it normally.
        # EnvSettingsSource holds a live view of the process environment.  Never mutate it:
        # config getters are deliberately re-evaluated after tests/commands alter os.environ.
        # A shallow source copy lets this schema omit its transport-only collision without
        # removing the legacy WS_WORKTREES override that the rest of bh still consumes.
        env_settings = copy(env_settings)
        env_vars = getattr(env_settings, "env_vars", None)
        if env_vars is not None:
            env_settings.env_vars = {
                name: value for name, value in env_vars.items() if name.lower() != "bh_worktrees"
            }
        return env_settings, init_settings, dotenv_settings, file_secret_settings


# ---- schema introspection (bh-5cgm.4: `bh config schema` + did-you-mean) ------
# Walks BeadhiveConfig's own fields (recursing into nested sub-models) to build the SAME
# dotted-key space `bh config get/set/unset` address — one source of truth for "what keys
# exist" (`bh config schema`) and "which known key is this typo closest to" (did-you-mean).
# No hand-maintained key list to drift from the model.


@dataclass(frozen=True)
class SchemaField:
    """One row of the schema dump: a dotted key + how BeadhiveConfig declares it."""

    path: str
    type: str
    default: str
    description: str


def _type_str(annotation: Any) -> str:
    """Render a field annotation as a short human string: `str | None`, `list[str]`,
    `'grpc' | 'http/protobuf'`, `WorktreesConfig`, …"""
    origin = typing.get_origin(annotation)
    if origin is types.UnionType or origin is typing.Union:
        return " | ".join(_type_str(a) for a in typing.get_args(annotation))
    if origin is typing.Literal:
        return " | ".join(repr(a) for a in typing.get_args(annotation))
    if origin in (list, dict):
        args = ", ".join(_type_str(a) for a in typing.get_args(annotation))
        return f"{origin.__name__}[{args}]" if args else origin.__name__
    if annotation is type(None):
        return "null"
    if isinstance(annotation, type):
        return annotation.__name__
    return str(annotation)


def _to_plain(value: Any) -> Any:
    """Collapse BaseModel instances (incl. nested in lists/dicts) to plain JSON-able data,
    so a default like ``worktrees.init``'s list of ``WorktreeInitRule`` renders as JSON
    instead of a python repr."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, ComplexityTier):
        return value.name
    if isinstance(value, list):
        return [_to_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _to_plain(v) for k, v in value.items()}
    return value


def _default_str(field_info) -> str:
    """Render a field's default (or ``default_factory()``) compactly; ``(required)`` when
    the field has neither (e.g. ``WorktreeInitRule.run``)."""
    if field_info.default_factory is not None:
        value = field_info.default_factory()
    elif field_info.default is PydanticUndefined:
        return "(required)"
    else:
        value = field_info.default
    text = json.dumps(_to_plain(value), default=str)
    return text if len(text) <= 60 else text[:57] + "..."


def _nested_model(annotation: Any) -> type[BaseModel] | None:
    """The BaseModel subclass a field recurses into, or None for a scalar/collection field.
    Only a bare model or ``Model | None`` counts — ``list[Model]``/``dict[str, Model]`` are
    described as a single collection row, not expanded (their members are dynamically keyed,
    not fixed config keys)."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    origin = typing.get_origin(annotation)
    if origin is types.UnionType or origin is typing.Union:
        models = [
            a
            for a in typing.get_args(annotation)
            if isinstance(a, type) and issubclass(a, BaseModel)
        ]
        if len(models) == 1:
            return models[0]
    return None


def _member_model(annotation: Any) -> type[BaseModel] | None:
    """The BaseModel a ``list[Model]``/``dict[str, Model]`` field holds, or None.

    Distinct from :func:`_nested_model` on purpose: those members are dynamically keyed, so
    they are described (`managed_repos[].furnish`) but never treated as settable keys."""
    for arg in typing.get_args(annotation):
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            return arg
    return None


# ---- Literal-range lookup (bh-aidze) ------------------------------------------
# `dolt.backend: shared-server` was accepted, persisted, and echoed back by `bh config show`
# as if in effect — `Literal["colima", "docker", "podman", "none"]` in DoltConfig, but neither
# `set_value`'s write-path `_validate` nor a bare `load()` checked a leaf's value against its
# OWN field's Literal range (as opposed to the section/key SHAPE `_validate` already checks).
# These two helpers give both call sites (`config._validate`, `config.literal_violations`) the
# same single source of truth `iter_schema_fields` already is for key SHAPE, now for value
# RANGE too — one schema walk, not two hand-written ones that could drift apart.


def _field_info(dotted: str, model: type[BaseModel] = BeadhiveConfig):
    """The leaf ``FieldInfo`` for *dotted*, walking nested sub-models one segment at a time —
    or ``None`` when any segment isn't a real field (unknown key, or a key belonging to a
    dynamically-keyed collection like ``managed_repos[].kind``, which this deliberately does
    not walk into)."""
    parts = dotted.split(".")
    node_model = model
    info = None
    for i, part in enumerate(parts):
        fields = _fields_by_key(node_model) if getattr(node_model, "model_fields", None) else None
        info = fields.get(part) if fields else None
        if info is None:
            return None
        if i == len(parts) - 1:
            return info
        nested = _nested_model(info.annotation)
        if nested is None:
            return None
        node_model = nested
    return info


def literal_choices(dotted: str) -> tuple[Any, ...] | None:
    """The allowed values for *dotted* if it (or its ``X | None`` wrapper) is a
    ``Literal[...]`` field, else ``None`` — either *dotted* isn't a known schema field, or it
    is one but isn't Literal-typed (nothing to range-check)."""
    info = _field_info(dotted)
    if info is None:
        return None
    annotation = info.annotation
    origin = typing.get_origin(annotation)
    if origin is typing.Literal:
        return typing.get_args(annotation)
    if origin is types.UnionType or origin is typing.Union:
        for arg in typing.get_args(annotation):
            if typing.get_origin(arg) is typing.Literal:
                return typing.get_args(arg)
    return None


def field_default(dotted: str) -> Any:
    """The schema default for *dotted* — the EFFECTIVE value a reader falls back to when the
    persisted one fails validation (bh-aidze's ``bh config show`` half). ``None`` when *dotted*
    isn't a known schema field, or is one with neither a default nor a ``default_factory``
    (e.g. a required nested-rule field like ``WorktreeInitRule.run``)."""
    info = _field_info(dotted)
    if info is None:
        return None
    if info.default_factory is not None:
        return info.default_factory()
    if info.default is PydanticUndefined:
        return None
    return info.default


def _persisted_key(model: type[BaseModel], name: str, info: Any) -> str:
    """The key a field is written under: its alias when the alias is the ONLY accepted
    spelling (``plugins.tracker-github``), else the field name. A model that also populates by
    name (``work.validate_overrides``) keeps reporting the field name, as it always has."""
    if isinstance(info.alias, str) and not model.model_config.get("populate_by_name"):
        return info.alias
    return name


def _fields_by_key(model: type[BaseModel]) -> dict[str, Any]:
    return {_persisted_key(model, name, info): info for name, info in model.model_fields.items()}


def iter_schema_fields(
    model: type[BaseModel] = BeadhiveConfig, prefix: str = ""
) -> list[SchemaField]:
    """Flatten *model*'s fields into dotted :class:`SchemaField` rows, recursing into nested
    sub-models (``otel.genai.model``, …) — the same key space `bh config get/set` operate on."""
    out: list[SchemaField] = []
    for name, info in _fields_by_key(model).items():
        path = f"{prefix}{name}"
        out.append(
            SchemaField(
                path, _type_str(info.annotation), _default_str(info), info.description or ""
            )
        )
        nested = _nested_model(info.annotation)
        if nested is not None:
            out.extend(iter_schema_fields(nested, prefix=f"{path}."))
            continue
        member = _member_model(info.annotation)
        if member is not None:
            # Members of a collection are dynamically keyed (`managed_repos.6.furnish`), so
            # they are NOT settable dotted keys and must stay out of `known_keys`. Marking
            # them `managed_repos[].furnish` keeps them discoverable in `bh config schema`
            # while remaining trivially filterable (bh-05w7).
            out.extend(iter_schema_fields(member, prefix=f"{path}[]."))
    return out


def known_keys(model: type[BaseModel] = BeadhiveConfig) -> list[str]:
    """Every dotted key BeadhiveConfig declares (section rows + leaves) — did-you-mean's
    universe of "known" keys. Collection-member rows (`…[].field`) are excluded: they describe
    a shape, not a key anyone can `bh config set`."""
    return [f.path for f in iter_schema_fields(model) if "[]" not in f.path]


def known_sections(model: type[BaseModel] = BeadhiveConfig) -> frozenset[str]:
    """Accepted top-level persisted sections derived from canonical fields and aliases."""

    names = set(CONFIG_SECTION_COMPATIBILITY_ALIASES)
    for name, info in model.model_fields.items():
        names.add(name)
        for alias in (info.alias, info.validation_alias, info.serialization_alias):
            if isinstance(alias, str):
                names.add(alias)
                continue
            for choice in getattr(alias, "choices", ()):
                if isinstance(choice, str):
                    names.add(choice)
    return frozenset(names)


def suggest_key(dotted: str, keys: list[str] | None = None, cutoff: float = 0.8) -> str | None:
    """Closest known dotted key to *dotted* (e.g. a typo'd `config get`/`set` argument), or
    None when nothing is close enough. A high cutoff means a hopelessly-wrong key — or a
    genuinely-just-unset one that happens to share a section prefix — gets no false-positive
    suggestion."""
    matches = difflib.get_close_matches(
        dotted, keys if keys is not None else known_keys(), n=1, cutoff=cutoff
    )
    if matches and matches[0] != dotted:
        return matches[0]
    return None


__all__ = (
    "AlertsConfig",
    "ArchiveConfig",
    "AttestConfig",
    "AttestImpactConfig",
    "AttestSemanticConfig",
    "AttestTrivialConfig",
    "AttestVersionBumpConfig",
    "AttestKeyConfig",
    "BackfillCollateConfig",
    "BackfillConfig",
    "BackfillCoverageConfig",
    "BackfillHistoryConfig",
    "BackfillJudgeConfig",
    "BackupConfig",
    "BEADLOG_XTDB_VALIDATED_IMAGE",
    "BeadhiveConfig",
    "BeadlogXtdbConfig",
    "BeadsConfig",
    "ClaudeConfig",
    "ConflictConfig",
    "CONFIG_SECTION_COMPATIBILITY_ALIASES",
    "DEFAULT_JUNK_GLOBS",
    "DEFAULT_PRECIOUS_GLOBS",
    "DEFAULT_PRECIOUS_MIN_BYTES",
    "DEFAULT_PRECIOUS_NAMES",
    "DevIdentity",
    "DimensionConfig",
    "DispatchConfig",
    "DoltConfig",
    "ExcludeConfig",
    "GenaiConfig",
    "GitWorkspaceConfig",
    "HerdrConfig",
    "HitchConfig",
    "HiveConfig",
    "HostConfig",
    "HostDaemonConfig",
    "HostDispatchConfig",
    "HostForwardConfig",
    "HostForwardServeConfig",
    "HostLeaseConfig",
    "HqConfig",
    "IdentityConfig",
    "IntakeConfig",
    "IntakeDiscoveryConfig",
    "IntakeExternalConfig",
    "KNOWN_TRACKER_ADAPTERS",
    "LogConfig",
    "ManagedRepoEntry",
    "ManagedRepoStores",
    "MetadataConfig",
    "ObservaloopConfig",
    "OrcaConfig",
    "OrcaWorktreesConfig",
    "OrgEntry",
    "OtelConfig",
    "PassthroughConfig",
    "PluginKernelSection",
    "PluginsConfig",
    "REGENERATE_PLACEHOLDERS",
    "RegenerateEntry",
    "ReleaseConfig",
    "GhActionsRoutingBackend",
    "GhActionsTrustPins",
    "LANDING_COLUMNS",
    "LocalRoutingBackend",
    "RemoteValidationConfig",
    "RoutingAccepts",
    "RoutingBackend",
    "TRUST_ACCEPT_COLUMNS",
    "TRUST_MODES",
    "VALIDATION_ROUTING_DEFERRED_TYPES",
    "VALIDATION_ROUTING_TYPES",
    "ValidationRoutingConfig",
    "ValidationTrustConfig",
    "routing_duration_seconds",
    "routing_name_is_safe",
    "validation_trust_problems",
    "RepowiseConfig",
    "RoutingConfig",
    "RoutingTierConfig",
    "SCHEMA_VERSION",
    "SUBSET_PLACEHOLDER",
    "SchemaField",
    "StoreDescriptor",
    "TrackerGithubConfig",
    "TrackerSyncConfig",
    "ValidationBrokerConfig",
    "WorkConfig",
    "WorktreeInitRule",
    "WorktreesConfig",
    "adapter_problems",
    "field_default",
    "iter_schema_fields",
    "known_keys",
    "known_sections",
    "literal_choices",
    "suggest_key",
)
