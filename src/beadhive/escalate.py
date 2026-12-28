"""`ws escalate <title> [--tool <name>] [--as <seat>]` — fire-and-forget HQ escalation.

An agent that hits a tool problem names the tool, hands it up to HQ, and **never blocks**.
Distinct from `ws report` (which needs a known hive): escalation is target-less — it always
lands in the Factory HQ store (kind=hq singleton), and routing is deliberately flat for now.

Write path (reuses `report.file_report` — one write path, no parallel bead-creation logic):
  1. Resolve the kind=hq hive via `registry.hive_of_kind` (the .3 resolver). With none, see
     below.
  2. Call `report.file_report` with the HQ prefix as the target and ``origin=ORIGIN_ESCALATION``
     (the new closed STATE_DIMENSIONS value,).
  3. `file_report` stamps `intake=untriaged` → the bead surfaces in `ws hub intake` /
     `bh hub intake` (the cross-hive aggregate read) immediately.
  4. After the bead lands, stamp the optional ``role:<derived>`` and ``tool:<name>`` metadata
     via ``bd set-state`` (best-effort; does not fail the escalation if these extra stamps fail).

Seat/role tagging
-----------------
The raiser's declared seat is derived from the ``--as`` / ``$BH_DEV`` (or deprecated
``$WS_DEV``/``$WS_CREW``) value via a simple
prefix map:  ``dev/`` → developer, ``disp/`` → dispatcher, the control-plane seats
(``super/`` → supervisor, ``dir/`` → director, ``cust/`` → custodian, ``ctrl/`` → controller),
``merge/`` → merger, ``review/`` → reviewer, and the Assurance/roadmap seats
(``warden/`` → warden, ``release/`` → releaser, ``ops/`` → operator).  Unrecognised prefixes
pass through unchanged.
The derived role is stamped as ``role:<value>`` via ``bd set-state`` (open dimension — no
validation gate, intentional).

No HQ (bh-ufne, bh-73dtoo, bh-2zogmu): never lose the signal, never suggest an HQ
----------------------------------------------------------------------------------
An HQ is optional and nobody gets one without asking for it. When no kind=hq hive is registered
the full escalation (title, tool, actor/role) is printed with a WARNING that it was NOT filed
anywhere, and what follows depends on `config.hq_configured`:

* **Never had an HQ** (one machine, the normal setup). Nothing is wrong, so nothing asks, nothing
  offers or suggests `hq init`. In a registered hive the output gives the `bh report` command
  that files it there, and it ends by saying to carry on and who to tell; there is no error
  line to repair. It is never filed there on its own. The exit code is 1: nothing was filed.
* **Has or had one** (a fault). The output names `config.hq_recovery`; also exit 1.
  On a TTY with the HQ folder still on disk, `hq init` (``hq.init_store``, a direct call) is
  offered first, which registers it again.

Direction (future): escalation routing chains may become configurable (different escalation
parents per hive). Having no parent stays valid (bh-73dtoo): ``hive onboard`` / ``hive ready``
report it as information.

Routing is FLAT → HQ only.  The up-chain auto-routing upgrade is deferred and is a
smart-target change to this verb, not a rewrite of the write path.
"""

from __future__ import annotations

import re
import shlex
import sys
import unicodedata

import typer

from . import bd_cli, config, registry
from .identity import _env_actor
from .state import ORIGIN_ESCALATION

# Seat-prefix → canonical role label value.  Extend as new seat prefixes land.
# Aligned to the roles/RBAC matrix (docs/design/roles-rbac-matrix.md): coord/->disp/,
# crew/->dev/, the superintendent split into four control-plane seats, plus the
# Assurance (warden) and roadmap (releaser/operator) seats.  contrib/ is intentionally
# left unmapped (passes through) — the contributor seat name is unchanged and out of scope.
_SEAT_ROLES: dict[str, str] = {
    # Integration plane
    "dev": "developer",
    "disp": "dispatcher",
    "review": "reviewer",
    "merge": "merger",
    # Control plane (superintendent split → four seats)
    "super": "supervisor",
    "dir": "director",
    "cust": "custodian",
    "ctrl": "controller",
    # Assurance plane
    "warden": "warden",
    # Release / Delivery (roadmap)
    "release": "releaser",
    "ops": "operator",
}

# Escalations are control-plane signals, filed as chores (not user-facing bugs/features).
ESCALATION_TYPE = "chore"


def role_from_seat(seat: str) -> str:
    """Derive the canonical role from a seat identifier (``crew/name`` → ``developer``).

    The prefix before the first ``/`` is mapped via ``_SEAT_ROLES``; unrecognised prefixes
    return the raw seat value so no information is silently dropped.  An empty seat returns
    an empty string (no role label stamped).
    """
    if not seat:
        return ""
    prefix = seat.split("/", 1)[0]
    return _SEAT_ROLES.get(prefix, seat)


def _is_interactive() -> bool:
    """True when stdin is a TTY — the only context where a consent prompt is possible."""
    return sys.stdin.isatty()


def _offer_hq_init(cfg) -> bool:
    """Offer to register the HQ whose folder is still on this host. True iff it was done.

    Interactive TTY only. Calls the ``hq init`` core (``hq.init_store``) directly, never a
    subprocess; ``hub.sync`` failures inside it do not block filing. A host with no HQ folder
    is never asked: it has no HQ to make, or one that is elsewhere and is joined (bh-2zogmu)."""
    if not _is_interactive() or not config.hq_folder_present():
        return False
    if not typer.confirm("no HQ store is registered — initialize one now?", default=True):
        return False
    from . import hq as hq_mod  # lazy: hq imports hub (bd-touching); escalate stays light

    hq_mod.init_store()
    return True


def _visible(text: str) -> str:
    """`text` with control and format characters written out (``\\x1b``), newlines kept. Printed
    raw they act on the terminal, and inside a pasted command they can end the paste."""
    return "".join(
        c.encode("unicode_escape").decode()
        if c != "\n" and unicodedata.category(c) in ("Cc", "Cf", "Cs")
        else c
        for c in text
    )


def _report_command(cfg, title: str, body: str, actor: str) -> str:
    """The `bh report` that files this into the hive the cwd is in, or "" outside a registered
    one. `-m` is always given, so the command never waits on stdin."""
    entry = registry.current_hive(cfg)
    if entry is None or entry not in (cfg.get("managed_repos") or []):
        return ""
    argv = [config.BINARY_ALIAS, "report", "--type", ESCALATION_TYPE]
    if "/" in actor:
        argv += ["--as", actor]
    argv += ["-m", body]
    if title.startswith("-"):
        argv.append("--")
    return shlex.join([*argv, str(entry.get("prefix", "")), title])


def _how_to_get_an_hq(cfg) -> str:
    """The next step after nothing was filed on a host that has or had an HQ: recover it."""
    return f"run {config.hq_recovery(cfg)[1]}"


def _print_unfiled(cfg, title: str, *, tool: str, actor: str, role: str) -> None:
    """Render the unfiled escalation to stderr so the signal is never silently lost."""
    title, tool, actor, role = (_visible(v) for v in (title, tool, actor, role))
    had_one = config.hq_configured(cfg)
    why = "no HQ store is registered" if had_one else "no HQ — none is needed on one machine"
    typer.echo(f"⚠ WARNING: this escalation was NOT filed anywhere: {why}.", err=True)
    typer.echo(f"  title: {title}", err=True)
    if tool:
        typer.echo(f"  tool:  {tool}", err=True)
    typer.echo(f"  actor: {actor}" + (f" (role: {role})" if role else ""), err=True)
    if had_one:
        typer.echo(f"  {_how_to_get_an_hq(cfg)} and re-raise the escalation.", err=True)
        return
    body = f"{title}\n\ntool: {tool}" if tool else title
    if command := _report_command(cfg, derive_title(title) or title[:TITLE_MAX], body, actor):
        typer.echo(f"  To file it in this hive: {command}", err=True)
    typer.echo("  Carry on, and tell the person or agent who gave you the work.", err=True)


def _stamp_extra(label_kv: str, new_id: str, hq_dir, actor: str) -> None:
    """Best-effort ``bd set-state`` for open-dimension metadata (role, tool).

    Failures are silently swallowed: the escalation bead is already filed and the raiser
    must not be blocked by a non-critical metadata stamp."""
    bd_cli.routes(hq_dir).issue_set_state(
        new_id,
        label_kv,
        reason=f"{config.BINARY_ALIAS} escalate metadata",
        actor=actor,
        capture=True,
    )


#: Longest title derived from an escalation message. bd rejects a title over 500 characters;
#: a much shorter one keeps `bh hq intake` / `bh work list` rows readable (bh-3egoy).
TITLE_MAX = 120


def derive_title(message: str, limit: int = TITLE_MAX) -> str:
    """A short bead title from a free-form escalation message: its first non-blank line, cut at
    the first sentence end when that fits, else at a word boundary with an ellipsis, never over
    ``limit`` characters. The full message goes in the description, so nothing is lost."""
    first = next((ln.strip() for ln in message.splitlines() if ln.strip()), "")
    if len(first) <= limit:
        return first
    for end in re.finditer(r"[.!?](?=\s)", first[:limit]):
        if end.end() >= 20:
            return first[: end.end()]
    cut = first[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + "…"


def file_escalation(
    title: str,
    *,
    tool: str = "",
    seat: str = "",
    cfg=None,
) -> tuple[int, str, str]:
    """File a fire-and-forget escalation bead into HQ.

    Returns ``(exit_code, error_message, new_id)`` — callers render ``error_message``.

    Reuses ``report.file_report`` with the kind=hq hive as the target and the closed
    ``origin=escalation`` channel (``ORIGIN_ESCALATION``).  Extra metadata (tool, role)
    is stamped best-effort after the bead lands.

    No HQ registered → print the unfiled content with a WARNING and return exit 1: with no error
    message on a host that never had an HQ, with the recovery command on one that has or had
    one (see the module docstring).
    """
    from . import report as report_mod

    cfg = cfg if cfg is not None else config.load()

    # The message may be long and multi-paragraph: a short title, the full text as the body.
    message = title
    title = derive_title(message) or message[:TITLE_MAX]
    description = message if message.strip() != title else ""

    # The actor for the audit trail is the raiser's seat identity.
    actor = seat or _env_actor()

    # No-HQ path: before any bd call. Filing into the local hive is never done on its own.
    hq_entry = registry.hive_of_kind(cfg, registry.HQ_KIND)
    if hq_entry is None and _offer_hq_init(cfg):
        cfg = config.load()  # init_store just registered the HQ — reload to pick it up
        hq_entry = registry.hive_of_kind(cfg, registry.HQ_KIND)
    if hq_entry is None:
        _print_unfiled(cfg, message, tool=tool, actor=actor, role=role_from_seat(seat))
        if not config.hq_configured(cfg):
            return 1, "", ""
        return (
            1,
            "escalation NOT filed — no HQ store is registered; "
            f"{_how_to_get_an_hq(cfg)} and re-raise (content printed above)",
            "",
        )

    # Delegate to the shared write path — one bead-creation path, no duplication.
    # file_report resolves the HQ entry by its prefix and stamps origin=escalation +
    # intake=untriaged.
    code, error, new_id = report_mod.file_report(
        registry.HQ_PREFIX,
        title,
        ESCALATION_TYPE,
        actor,
        cfg=cfg,
        origin=ORIGIN_ESCALATION,
        description=description,
    )
    if error:
        return code, error, new_id

    # Stamp optional open-dimension metadata best-effort (no validation gate; not a closed dim).
    hq_dir = registry.hive_dir(hq_entry)
    role = role_from_seat(seat)
    if role:
        _stamp_extra(f"role={role}", new_id, hq_dir, actor)
    if tool:
        _stamp_extra(f"tool={tool}", new_id, hq_dir, actor)

    return 0, "", new_id
