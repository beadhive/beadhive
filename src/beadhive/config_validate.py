"""validate_config() — check a loaded config dict against :class:`BeadhiveConfig` and turn
pydantic errors + known ws-era renames into an actionable ``{level, message}`` problem list.

A pure, read-only layer over the schema (bh-5cgm.2): it never writes. It reuses the same
``{level, message}`` problem shape as the config write-path (``config._problem`` — ``error``
rejects, ``warning`` proceeds) so the CLI can echo both through the existing
``_echo_problems``.

The ws→bh rename table (rig→hive cutover, home-dir move, env prefix) is the authoritative
old→new mapping from ``docs/design/rig-to-hive-rename.md`` and ``home_migration.py``: a
stale/ported config that still carries an old key gets an actionable "renamed to X" message
naming the current key, on top of the raw pydantic rejection.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence

from pydantic import ValidationError

from .config import _problem
from .modules.config.application import plugin_settings, validation_routing
from .modules.config.application.validation_routing import RoutingFindings
from .modules.config.contracts import SCHEMA_VERSION, BeadhiveConfig, routing_name_is_safe
from .modules.config.domain.runtime_names import validate_runtime_name

# Structurally-renamed config keys pydantic now rejects (extra="forbid" → extra_forbidden):
# old dotted key -> current dotted key. Source: docs/design/rig-to-hive-rename.md.
RENAMED_KEYS: dict[str, str] = {
    "otel.rig": "otel.hive",
    "git_workspace.rig_match": "git_workspace.hive_match",
}

# Keys DELETED outright (bh-hsus.4): pydantic rejects them the same `extra_forbidden` way a
# renamed key is rejected, but there is no "new" name to point at — `config.py`'s
# migrate_hive_keys_if_needed() silently drops them from the persisted file on the next real
# CLI invocation. A stray one seen here just means that migration hasn't run yet, so it is a
# non-blocking WARNING, not an error: "does not error" is the bh-hsus.4 acceptance bar.
REMOVED_KEYS: dict[str, str] = {
    "git_workspace.enabled": (
        "git-workspace is now a required dependency (bh-hsus.4) — this flag is ignored and "
        "safe to delete."
    ),
}

# Pre-rebrand home-dir markers (~/.ws) — a string VALUE still rooted here is accepted by the
# schema but points at the wrong home, so it warns rather than errors. See home_migration.
OLD_HOME_MARKERS: tuple[str, ...] = ("~/.ws/", "~/.ws", "/.ws/")

# Full ws→bh reference table the validator prints so a ported config gets the whole picture:
# the two renamed keys plus the home-dir move and the env-var prefix. (label, old, new).
RENAMES: tuple[tuple[str, str, str], ...] = (
    ("key", "otel.rig", "otel.hive"),
    ("key", "git_workspace.rig_match", "git_workspace.hive_match"),
    ("home dir", "~/.ws", "~/.beadhive"),
    ("env prefix", "WS_*", "BH_*"),
)


def renamed_key_table() -> list[str]:
    """The ws→bh old→new rename table as aligned display lines (header + rows)."""
    rows = [("what", "ws-era (old)", "current (bh)"), *RENAMES]
    w_kind = max(len(r[0]) for r in rows)
    w_old = max(len(r[1]) for r in rows)
    return [f"  {kind:<{w_kind}}  {old:<{w_old}}  →  {new}" for kind, old, new in rows]


def renamed_keys_present(cfg) -> list[tuple[str, str]]:
    """``(old, new)`` for each structurally-renamed ws-era key actually present in ``cfg``."""
    present: list[tuple[str, str]] = []
    if not isinstance(cfg, Mapping):
        return present
    for old, new in RENAMED_KEYS.items():
        section, _, leaf = old.partition(".")
        sec = cfg.get(section)
        if isinstance(sec, Mapping) and leaf in sec:
            present.append((old, new))
    return present


#: The config path whose child keys are trust entry names (global ``work`` and each
#: ``managed_repos[i].work``). A name there may be credential-shaped, so no message prints it.
_TRUST_PARENT = ("work", "validation_trust")


def _is_trust_name(parents: Sequence[object]) -> bool:
    """Whether the key below ``parents`` is a `work.validation_trust` entry name."""
    return tuple(parents[-2:]) == _TRUST_PARENT


def _shown(part: object, parents: Sequence[object]) -> str:
    """``part`` as a message may print it: a trust entry name that fails
    ``routing_name_is_safe`` becomes ``<name>`` (trust ADR D3: no message echoes a value that
    could be a secret, and a schema error location is a message too)."""
    if _is_trust_name(parents) and not routing_name_is_safe(part):
        return "<name>"
    return str(part)


def _string_leaves(
    node, prefix: str = "", parents: tuple[object, ...] = ()
) -> Iterator[tuple[str, str]]:
    """Yield ``(dotted_key, value)`` for every string leaf in a nested config mapping/list.

    A credential-shaped trust entry name prints as ``<name>`` in ``dotted_key``."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            shown = _shown(key, parents)
            dotted = f"{prefix}.{shown}" if prefix else shown
            yield from _string_leaves(value, dotted, (*parents, key))
    elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        for i, value in enumerate(node):
            yield from _string_leaves(value, f"{prefix}[{i}]", (*parents, i))
    elif isinstance(node, str):
        yield prefix, node


def _dotted(loc) -> str:
    """A pydantic error location as a dotted key, a credential-shaped trust entry name (under
    `work.validation_trust` or `managed_repos[i].work.validation_trust`) shown as ``<name>``."""
    return ".".join(_shown(part, loc[:i]) for i, part in enumerate(loc))


def _attest_disable_problems(validated: BeadhiveConfig) -> list[dict]:
    """Visible, non-gating findings for every explicitly disabled attest key.

    Schema validation owns the invalid cases (missing reason or timezone). This helper reports
    valid-but-degraded operation, including stale metadata whose expiry has already re-enabled
    the key fail-closed.
    """
    catalogs = [("work.attest", validated.work.attest.keys)]
    catalogs.extend(
        (
            f"managed_repos[{i}].work.attest",
            entry.work.attest.keys,
        )
        for i, entry in enumerate(validated.managed_repos)
        if entry.work is not None and entry.work.attest.keys
    )
    problems: list[dict] = []
    for scope, keys in catalogs:
        for key in keys:
            if key.enabled:
                continue
            expiry = key.disabled_until.isoformat() if key.disabled_until else ""
            if key.is_disabled():
                until = f" until {expiry}" if expiry else " with no expiry"
                message = f"`{scope}` key `{key.name}` is DISABLED{until} — {key.disabled_reason}"
            else:
                message = (
                    f"`{scope}` key `{key.name}` has an expired disable ({expiry}) — it runs "
                    "fail-closed now; set `enabled: true` or remove the stale disable metadata."
                )
            problems.append(_problem("warning", message))
    return problems


def _per_hive_only_problems(validated: BeadhiveConfig) -> list[dict]:
    """A global ``work.conflict.regenerate`` is ignored (generated-artifacts ADR A1.7): its
    generator commands are specific to one tree, so only ``hives.<id>.work.conflict.regenerate``
    is read. Accepted by the schema (the section is shared), so this is a warning, not an error.

    Only a non-empty value warns: an explicit empty list is the default (``model_dump()`` always
    carries ``regenerate: []``), so it configures nothing and must validate clean."""
    if not validated.work.conflict.regenerate:
        return []
    return [
        _problem(
            "warning",
            "`work.conflict.regenerate` is per-hive only and is ignored globally — set "
            "`hives.<id>.work.conflict.regenerate` for the hive whose tree the commands belong "
            "to, and remove the global value.",
        )
    ]


def _schema_version_problem(cfg: Mapping) -> dict | None:
    """A ``schema_version`` staleness problem, or None when it matches the current schema.

    A missing or older ``schema_version`` gates (``error``): a fresh ``bh config init`` always
    stamps the current version, so its absence means a hand-rolled/ported ws-era config that
    predates versioning — the exact case bh-5cgm.7's agentic-update offer addresses. A newer
    version also gates (this bh can't understand it)."""
    sv = cfg.get("schema_version")
    if sv is None:
        return _problem(
            "error",
            f"schema_version is not set — this config predates schema versioning; add "
            f"`schema_version: {SCHEMA_VERSION}` (the current schema).",
        )
    if isinstance(sv, int) and sv < SCHEMA_VERSION:
        return _problem(
            "error",
            f"schema_version {sv} is older than the current schema ({SCHEMA_VERSION}).",
        )
    if isinstance(sv, int) and sv > SCHEMA_VERSION:
        return _problem(
            "error",
            f"schema_version {sv} is newer than this bh understands ({SCHEMA_VERSION}) "
            "— upgrade bh.",
        )
    return None


def runtime_problems(validated: BeadhiveConfig) -> list[dict]:
    """Strict "at use" findings for `work.runtime`, at host and per-hive scope.

    Config load checks the name's syntax only; this is where an unregistered name (with no
    installed `beadhive.runtimes` entry point) becomes an error naming the registered runtimes."""
    scopes = [("work.runtime", validated.work.runtime)]
    scopes.extend(
        (f"managed_repos[{i}].work.runtime", entry.work.runtime)
        for i, entry in enumerate(validated.managed_repos)
        if entry.work is not None and "runtime" in entry.work.model_fields_set
    )
    problems: list[dict] = []
    for scope, name in scopes:
        try:
            validate_runtime_name(name)
        except ValueError as exc:
            problems.append(_problem("error", f"`{scope}`: {exc}"))
    return problems


def plugin_settings_problems(cfg) -> list[dict]:
    """Errors from the checks third-party plugins declare for their `plugins.<id>` settings
    (host-wide and each hive's merged view), naming keys and never values.

    Separate from :func:`validate_config` on purpose: the frame heartbeat reports that verdict,
    and a plugin's own check must not decide a frame's eligibility."""
    return [_problem("error", row.render()) for row in plugin_settings.check_config(cfg)]


def _work_of(document) -> Mapping:
    work = document.get("work") if isinstance(document, Mapping) else None
    return work if isinstance(work, Mapping) else {}


def _routing_scopes(cfg, host=None) -> list[tuple[str, RoutingFindings]]:
    """Routing/trust findings for the global scope, then each hive's effective config, each
    hive keeping only what the global scope does not already report. ``host`` is this host's
    own document (host.yaml): its ``work.validation_routing.enabled: false`` turns routing off
    in every scope, whatever a hive sets (routing ADR D1)."""
    from .config_work_settings import attest_config

    raw = dict(cfg) if isinstance(cfg, Mapping) else {}
    global_work = _work_of(raw)
    host_work = _work_of(host)
    scopes = [("work", validation_routing.check_scope(global_work, None, host_work=host_work))]
    seen_problems, seen_notes = set(scopes[0][1].problems), set(scopes[0][1].notes)
    for i, entry in enumerate(raw.get("managed_repos") or []):
        if not isinstance(entry, Mapping):
            continue
        hive_work = _work_of(entry)
        catalog = [key.name for key in attest_config(raw, entry).keys] or None
        found = validation_routing.check_scope(
            global_work, hive_work, host_work=host_work, catalog=catalog
        )
        label = entry.get("prefix") or entry.get("repo") or str(i)
        scopes.append(
            (
                f"managed_repos[{i}] ({label})",
                RoutingFindings(
                    problems=tuple(p for p in found.problems if p not in seen_problems),
                    notes=tuple(n for n in found.notes if n not in seen_notes),
                ),
            )
        )
    return scopes


def validation_routing_problems(cfg, host=None) -> list[dict]:
    """Errors from `work.validation_routing` / `work.validation_trust` on the effective config
    of the global scope and of every hive (routing ADR D3, trust ADR section 8). ``host`` is
    this host's own document (``config.load_host()``), read for its one-way routing off switch;
    None reads no host layer.

    Separate from :func:`validate_config` on purpose: these are refused at use (the router and
    the trust seam re-check them), and a routing misconfiguration must not decide a frame's
    heartbeat eligibility."""
    return [
        _problem("error", f"`{scope}`: {problem}")
        for scope, found in _routing_scopes(cfg, host)
        for problem in found.problems
    ]


def validation_routing_shard_problems(cfg, host=None) -> list[dict]:
    """The shard refusals the router would print at every gate of a hive (bh-ep351k): a key an
    enabled gh-actions entry shards (``shards`` > 1) whose ``attest-<key>`` recipe, expanded as
    the shard runner expands it, does not have exactly one pytest line.

    Unlike :func:`validation_routing_problems` this reads each hive's checkout: the justfile at
    the tip of its ``integration_branch``, dry-run by ``just`` from a scratch copy.  A hive
    whose checkout or justfile is not on this host, or a host without ``just``, is skipped (the
    gate still refuses at use).  The default config shards nothing and reads no file.  ``host``
    as for :func:`validation_routing_problems`."""
    from . import registry
    from .bootstrap.validation_routing import configured_shard_problems

    raw = dict(cfg) if isinstance(cfg, Mapping) else {}
    host_work = _work_of(host)
    problems: list[dict] = []
    for i, entry in enumerate(raw.get("managed_repos") or []):
        if not isinstance(entry, Mapping) or str(entry.get("kind", "")) == registry.HQ_KIND:
            continue
        try:
            repo = registry.hive_dir(entry)
            found = configured_shard_problems(raw, entry, str(repo), host_work=host_work)
        except Exception:  # noqa: BLE001 - e.g. no identity triplet: schema validation's to report
            continue
        label = entry.get("prefix") or entry.get("repo") or str(i)
        problems.extend(
            _problem("error", f"`managed_repos[{i}] ({label})`: work.validation_routing {p}")
            for p in found or ()
        )
    return problems


def validation_routing_notes(cfg, host=None) -> list[str]:
    """The doctor-note hook: trust entries inert in some scope (an unrouted trust name, or an
    ``accept``-mode remote entry in a ``pr`` or ``loose`` hive, OD1 = A). Never a refusal.
    ``host`` as for :func:`validation_routing_problems`."""
    return [
        f"`{scope}`: {note}" for scope, found in _routing_scopes(cfg, host) for note in found.notes
    ]


def validate_config(cfg) -> list[dict]:
    """Validate ``cfg`` (a loaded config dict) against :class:`BeadhiveConfig`.

    Returns a list of ``{level, message}`` problems — ``error`` rejects, ``warning`` proceeds;
    an empty list means the config is clean. Pure/read-only: never writes.

    - Each renamed ws-era key present (``otel.rig`` → ``otel.hive`` …) becomes an actionable
      ``error`` naming the current key, replacing pydantic's opaque "extra_forbidden".
    - Each deleted-outright key present (``git_workspace.enabled`` …) becomes a non-blocking
      ``warning`` — no new key to rename to, and the CLI's own migration drops it silently.
    - Any other unknown key is an ``error`` (schema forbids extras at every level).
    - A wrong-type / out-of-enum value is an ``error`` carrying pydantic's message.
    - A missing/older ``schema_version`` is an ``error`` (see ``_schema_version_problem``);
      any value still rooted under the old ``~/.ws`` home is a ``warning`` (accepted, stale).
    """
    raw = dict(cfg) if isinstance(cfg, Mapping) else {}
    problems: list[dict] = []

    sv_problem = _schema_version_problem(raw)
    if sv_problem is not None:
        problems.append(sv_problem)

    validated = None
    try:
        validated = BeadhiveConfig.model_validate(raw)
    except ValidationError as exc:
        for err in exc.errors():
            dotted = _dotted(err["loc"])
            if err["type"] == "extra_forbidden":
                new = RENAMED_KEYS.get(dotted)
                removed_note = REMOVED_KEYS.get(dotted)
                if new:
                    problems.append(
                        _problem("error", f"`{dotted}` was renamed to `{new}` — rename this key.")
                    )
                elif removed_note:
                    problems.append(_problem("warning", f"`{dotted}` was removed — {removed_note}"))
                else:
                    from .modules.config import contracts as config_schema

                    message = (
                        f"unknown config key `{dotted}` — not part of schema v{SCHEMA_VERSION}."
                    )
                    suggestion = config_schema.suggest_key(dotted)
                    if suggestion:
                        message += f" — did you mean `{suggestion}`?"
                    problems.append(_problem("error", message))
            else:
                problems.append(_problem("error", f"`{dotted}`: {err['msg']}"))

    if validated is not None:
        problems.extend(_attest_disable_problems(validated))
        problems.extend(_per_hive_only_problems(validated))
        problems.extend(runtime_problems(validated))

    for dotted, value in _string_leaves(raw):
        if any(marker in value for marker in OLD_HOME_MARKERS):
            problems.append(
                _problem(
                    "warning",
                    f"`{dotted}` points under the old home `~/.ws` — the new home is "
                    "`~/.beadhive`.",
                )
            )

    return problems


# ---- stale config → paste-ready agentic-update offer (bh-5cgm.7) --------------
# The operator's chosen stance while user count is low: instead of a deterministic migrator,
# offer to have a coding agent update a stale/ported config to the current schema. We describe
# the concrete deltas; an agent (or the user) applies them, preserving comments + formatting.


def stale_deltas(cfg) -> list[str]:
    """Concrete, human-readable deltas from ``cfg`` to the current schema (v{SCHEMA_VERSION}).

    Empty == not stale. Covers a missing/older ``schema_version``, each renamed ws-era key
    present, and any value still rooted under the old ``~/.ws`` home. A wrong-type value is a
    validation error, not staleness, so it is deliberately NOT a delta here."""
    deltas: list[str] = []
    if not isinstance(cfg, Mapping):
        return deltas

    sv = cfg.get("schema_version")
    if sv is None:
        deltas.append(f"add `schema_version: {SCHEMA_VERSION}` (this config predates versioning)")
    elif isinstance(sv, int) and sv < SCHEMA_VERSION:
        deltas.append(f"bump `schema_version` from {sv} to {SCHEMA_VERSION}")

    for old, new in renamed_keys_present(cfg):
        deltas.append(f"rename key `{old}` → `{new}`")

    for dotted, value in _string_leaves(cfg):
        if any(marker in value for marker in OLD_HOME_MARKERS):
            deltas.append(f"repoint `{dotted}` from the old home `~/.ws` to `~/.beadhive`")

    return deltas


def is_stale(cfg) -> bool:
    """Whether ``cfg`` carries any staleness (renamed key, missing/old schema_version, old home
    path) — i.e. whether an agentic-update offer applies."""
    return bool(stale_deltas(cfg))


def agentic_update_prompt(cfg) -> str | None:
    """A self-contained, paste-ready instruction for a coding agent to bring a stale config to
    schema v{SCHEMA_VERSION}. Returns None when the config is already current (no offer).

    NOT a deterministic migrator and NOT an auto-write: it just describes the concrete deltas
    (see :func:`stale_deltas`) for the user or an agent to apply, preserving comments/formatting.
    """
    deltas = stale_deltas(cfg)
    if not deltas:
        return None
    lines = [
        f"Update my Beadhive config (~/.beadhive/config.yaml) to schema version "
        f"{SCHEMA_VERSION}. Apply exactly these changes, preserving all comments, key order,",
        "and formatting — change only the keys listed:",
        "",
        *(f"  - {delta}" for delta in deltas),
        "",
        "Also update anything that drives bh from the environment: the `WS_*` env-var prefix",
        "is now `BH_*` (e.g. `WS_HOME` → `BH_HOME`).",
        "Do not add, remove, or reorder any other keys; leave every unlisted value untouched.",
    ]
    return "\n".join(lines)
