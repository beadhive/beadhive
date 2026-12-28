"""Named ``bd`` argv routes used by the root compatibility shell.

The root application owns policy and composition.  This module owns the remaining mechanical
translation from semantic operations to ``bd`` argv, keeping that translation independently
testable and preventing new inline command builders from accumulating in ``src/beadhive``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .gates import candidate_gates, listed_gates
from .swarms import swarm_list
from .transport import BdTransport

__all__ = ["CliRoutes", "github_pull_only_argv", "github_repull_argv", "public_snapshot_argv"]

#: bd reads a ``--metadata`` JSON document from a file; the process stdin is the one that needs no
#: temporary file and survives a forwarded invocation (the transport carries ``text_input``).
_STDIN_JSON = "@/dev/stdin"


def public_snapshot_argv(output: Path) -> list[str]:
    """The deliberately narrow one-hive public snapshot route."""
    return ["export", "-o", str(output)]


#: Read-only: what the Dolt working set holds that HEAD does not. bd 1.3.0 prints a JSON list of
#: ``{IssueID, DiffType, OldValue, NewValue}`` entries when dirty, and the plain text ``No changes
#: between HEAD and WORKING`` (exit 0, not ``[]``) when clean.
_WORKING_SET_DIFF_ARGV = ["diff", "HEAD", "WORKING", "--json"]


def github_pull_only_argv(*, dry_run: bool = False) -> list[str]:
    """The ONE GitHub sync shape a public projection store runs (bh-lniwf.6).

    GitHub is authoritative for that store, so the sync is pull-only and every conflict resolves
    to GitHub's version. No branch adds ``--push-only``, ``--issues`` or ``--parent``."""
    args = ["github", "sync", "--pull-only", "--prefer-github"]
    if dry_run:
        args.append("--dry-run")
    return args


def github_repull_argv(numbers: Iterable[int]) -> list[str]:
    """The pull-only re-fetch of named GitHub issue NUMBERS (bh-clqa5's overlap re-pull).

    Still pull-only with GitHub winning every conflict; ``--issues=`` carries positive issue
    numbers only (bd fetches each one), never a bead id, so nothing local is selected to push."""
    picked = sorted({int(n) for n in numbers})
    if not picked or picked[0] <= 0:
        raise ValueError("github_repull_argv needs at least one positive GitHub issue number")
    return [*github_pull_only_argv(), "--issues=" + ",".join(str(n) for n in picked)]


class CliRoutes:
    """The shell's named compatibility routes over a caller supplied transport."""

    def __init__(self, bd: BdTransport, cwd: Any) -> None:
        self._bd = bd
        self._cwd = cwd

    def issue_list(
        self,
        *,
        label: str = "",
        status: str = "",
        all_: bool = False,
        include_infra: bool = False,
        limit: int | None = None,
        strict: bool = False,
        label_first: bool = False,
        external_ref: str = "",
        has_metadata_key: str = "",
    ) -> Any:
        args = ["list"]
        if all_:
            args.append("--all")
        if include_infra:
            args.append("--include-infra")
        if limit is not None:
            args += ["--limit", str(limit)]
        filters = []
        if label_first and label:
            filters += ["--label", label]
        if status:
            filters += ["--status", status]
        if not label_first and label:
            filters += ["--label", label]
        if external_ref:
            filters += ["--external-ref", external_ref]
        if has_metadata_key:
            filters += ["--has-metadata-key", has_metadata_key]
        args += filters
        if strict:
            return self._bd.json(args, self._cwd, strict=True)
        return self._bd.json(args, self._cwd)

    def issue_show_raw(self, bead: str) -> Any:
        """The un-normalized ``bd show --json`` shape (object or one-element list)."""
        return self._bd.json(["show", bead], self._cwd)

    def ready_all(self) -> Any:
        """Every ready issue in bd's dependency order, without its default 100-row cap."""
        return self._bd.json(["ready", "--limit", "0"], self._cwd)

    def presentation_show(self, bead: str, extra_args: Iterable[str] = ()) -> Any:
        """Stream-compatible ``bd show`` presentation with intentionally opaque CLI flags."""
        return self._bd.run(["show", bead, *extra_args], self._cwd, capture=True)

    def presentation_list(self, extra_args: Iterable[str] = ()) -> Any:
        """Stream-compatible ``bd list`` presentation with intentionally opaque CLI flags."""
        return self._bd.run(["list", *extra_args], self._cwd, capture=True)

    def molecule_children(self, molecule: str) -> Any:
        """Raw JSON process result for the molecule's direct children."""
        return self._bd.run(["show", molecule, "--children", "--json"], self._cwd, capture=True)

    def ready_explanation_all(self) -> Any:
        """Raw JSON readiness explanation, including ephemeral rows and without a row cap."""
        return self._bd.run(
            ["ready", "--include-ephemeral", "--explain", "--limit", "0", "--json"],
            self._cwd,
            capture=True,
        )

    def ready_including_ephemeral_all(self) -> Any:
        """Raw JSON ready rows, including ephemeral rows and without a row cap."""
        return self._bd.run(
            ["ready", "--include-ephemeral", "--limit", "0", "--json"],
            self._cwd,
            capture=True,
        )

    def gate_list(self, *, include_resolved: bool = False, strict: bool = False) -> Any:
        args = ["gate", "list", "--limit", "0"]
        if include_resolved:
            args.append("--all")
        if strict:
            return self._bd.json(args, self._cwd, strict=True)
        return self._bd.json(args, self._cwd)

    def gates_naming(self, bead: str, *, include_resolved: bool = False) -> Any:
        """The gates that may name ``bead``, not the whole listing (:mod:`.gates`)."""
        return candidate_gates(self._bd, bead, self._cwd, include_resolved=include_resolved)

    def listed_gates(self, *, include_resolved: bool = False) -> list[dict] | None:
        """The listing, ``None`` when it could not be read (:func:`.gates.listed_gates`)."""
        return listed_gates(self._bd, self._cwd, include_resolved=include_resolved)

    def gate_list_raw(self, *, include_resolved: bool = False) -> Any:
        """Captured JSON form, preserving the distinction between ``null`` and command failure."""
        args = ["gate", "list", "--limit", "0"]
        if include_resolved:
            args.append("--all")
        return self._bd.run([*args, "--json"], self._cwd, capture=True)

    def gate_create(
        self,
        bead: str,
        gate_type: str,
        reason: str = "",
        *,
        await_id: str = "",
        actor: str = "",
        capture: bool = False,
    ) -> Any:
        """`bd gate create`; ``await_id`` is the condition a `gh:pr` / `gh:run` gate waits on
        (the PR number / run id) — without it bd's gate check can never resolve such a gate."""
        args = ["gate", "create", "--blocks", bead, "--type", gate_type, "--reason", reason]
        if await_id:
            args += ["--await-id", await_id]
        return self._bd.run(
            args,
            self._cwd,
            actor=actor,
            capture=capture,
        )

    def gate_resolve(self, gate_id: str, *, reason: str = "", actor: str = "") -> Any:
        args = ["gate", "resolve", gate_id]
        if reason:
            args += ["--reason", reason]
        return self._bd.run(args, self._cwd, actor=actor)

    def issue_claim(self, bead: str, *, actor: str = "") -> Any:
        return self._bd.run(["update", bead, "--claim"], self._cwd, actor=actor)

    def issue_release_claim(self, bead: str, *, actor: str = "", capture: bool = False) -> Any:
        """Return a deliberately cancelled claim to the immediately dispatchable open state."""
        return self._bd.run(
            ["update", bead, "--status", "open", "--assignee", ""],
            self._cwd,
            actor=actor,
            capture=capture,
        )

    def issue_update_fields(
        self,
        bead: str,
        *,
        issue_type: str = "",
        priority: str = "",
        actor: str = "",
        capture: bool = False,
    ) -> Any:
        args = ["update", bead]
        if issue_type:
            args += ["--type", issue_type]
        if priority:
            args += ["--priority", priority]
        return self._bd.run(args, self._cwd, actor=actor, capture=capture)

    def issue_assign(
        self, bead: str, assignee: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        return self._bd.run(["assign", bead, assignee], self._cwd, actor=actor, capture=capture)

    def issue_close(
        self,
        beads: str | Iterable[str],
        *,
        reason: str,
        actor: str = "",
        force: bool = False,
        capture: bool = False,
    ) -> Any:
        ids = [beads] if isinstance(beads, str) else list(beads)
        args = ["close", *ids]
        if reason:
            args += ["--reason", reason]
        if force:
            args.append("--force")
        return self._bd.run(args, self._cwd, actor=actor, capture=capture)

    def issue_close_held(
        self, bead: str, *, reason: str, actor: str = "", capture: bool = False
    ) -> Any:
        """The held close: ``bd close --force`` for ONE bead, overriding only bd's refusal to close
        a bead that still has a live blocker (its own ``intake-hold:`` gate). Callers other than the
        intake report store's ``close`` use :meth:`issue_close`."""
        return self.issue_close(bead, reason=reason, actor=actor, force=True, capture=capture)

    def issue_reopen(self, bead: str) -> Any:
        return self._bd.run(["reopen", bead], self._cwd)

    def issue_note(self, bead: str, note: str) -> Any:
        return self._bd.run(["note", bead, note], self._cwd)

    def issue_set_state(
        self,
        bead: str,
        state: str,
        *,
        reason: str,
        actor: str = "",
        capture: bool = False,
    ) -> Any:
        return self._bd.run(
            ["set-state", bead, state, "--reason", reason],
            self._cwd,
            actor=actor,
            capture=capture,
        )

    def issue_add_label(self, bead: str, label: str, *, actor: str = "") -> Any:
        return self._bd.run(["label", "add", bead, label], self._cwd, actor=actor)

    def issue_remove_label(
        self, bead: str, label: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        return self._bd.run(
            ["label", "remove", bead, label], self._cwd, actor=actor, capture=capture
        )

    def config_list(self) -> Any:
        """Every hive config row (``bd config list --json``) as a flat key -> value map."""
        return self._bd.json(["config", "list"], self._cwd)

    def config_get(self, key: str) -> Any:
        """One hive config row (``bd config get <key> --json``), or ``None`` when unreadable."""
        return self._bd.json(["config", "get", key], self._cwd)

    def config_set(self, key: str, value: str, *, actor: str = "") -> Any:
        """Store one hive config row (versioned with the hive's data)."""
        return self._bd.run(["config", "set", key, value], self._cwd, actor=actor, capture=True)

    def config_unset(self, key: str, *, actor: str = "") -> Any:
        """Drop one hive config row so its reader falls back to its default."""
        return self._bd.run(["config", "unset", key], self._cwd, actor=actor, capture=True)

    def issue_set_external_ref(
        self, bead: str, external_ref: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        return self._bd.run(
            ["update", bead, "--external-ref", external_ref],
            self._cwd,
            actor=actor,
            capture=capture,
        )

    def issue_set_metadata(self, bead: str, value: str, *, capture: bool = False) -> Any:
        return self._bd.run(["update", bead, "--set-metadata", value], self._cwd, capture=capture)

    def issue_update_metadata(self, bead: str, payload: str, *, capture: bool = False) -> Any:
        return self._bd.run(["update", bead, "--metadata", payload], self._cwd, capture=capture)

    def issue_set_metadata_document(
        self,
        bead: str,
        key: str,
        document: Mapping[str, Any],
        *,
        actor: str = "",
        capture: bool = True,
    ) -> Any:
        """Rewrite ONE top-level metadata key of ``bead`` with ``document``, whole.

        ``bd update --metadata`` merges top-level keys and replaces a key's value wholesale, so
        every other key survives. The JSON travels on stdin (``@/dev/stdin``), never argv: a
        document may be megabytes and one argv string is capped near 128 KiB. ``key`` is one flat
        top-level key whose dot, if any, is part of the key and not a JSON path."""
        return self._bd.run(
            ["update", bead, "--metadata", _STDIN_JSON],
            self._cwd,
            actor=actor,
            capture=capture,
            text_input=json.dumps({key: document}, sort_keys=True),
        )

    def issue_export_jsonl(self, *, all_: bool = False, output: Path | None = None) -> Any:
        """Captured ``bd export``: the one bulk read of every issue row as JSONL (stdout, or
        ``output``). ``all_`` adds infra, templates, gates and memories; a reader skips the
        non-issue ``_type`` lines itself."""
        args = ["export"]
        if output is not None:
            args += ["-o", str(output)]
        if all_:
            args.append("--all")
        return self._bd.run(args, self._cwd, capture=True)

    def issue_history(self, bead: str) -> Any:
        """Captured ``bd history <bead> --json``: the commit snapshots of one issue, newest first.
        The one targeted read that still knows a hard-deleted bead (``bd export`` does not); a
        caller reads one bead, never a scan (``bd history`` is slow)."""
        return self._bd.run(["history", bead, "--json"], self._cwd, capture=True)

    def issue_apply_changes(
        self,
        bead: str,
        *,
        fields: Mapping[str, str] | None = None,
        add_labels: Iterable[str] = (),
        remove_labels: Iterable[str] = (),
        status: str = "",
        metadata: Mapping[str, Any] | None = None,
        force: bool = False,
        actor: str = "",
    ) -> Any:
        """ONE captured ``bd update`` carrying a batch of changes to one bead: field flags
        (``fields`` maps a ``bd update`` flag name such as ``title`` or ``acceptance`` to its
        value), label adds/removes, a non-closing status, and a top-level-merge metadata document
        on stdin. ``force`` lets an assignee change override a live claim."""
        args = ["update", bead]
        for flag, value in (fields or {}).items():
            args.append(f"--{flag}={value}")  # one token: a value may begin with "-"
        for label in add_labels:
            args += ["--add-label", label]
        for label in remove_labels:
            args += ["--remove-label", label]
        if status:
            args += ["--status", status]
        if force:
            args.append("--force")
        if metadata:
            args += ["--metadata", _STDIN_JSON]
            return self._bd.run(
                args,
                self._cwd,
                actor=actor,
                capture=True,
                text_input=json.dumps(dict(metadata), sort_keys=True),
            )
        return self._bd.run(args, self._cwd, actor=actor, capture=True)

    def issue_unset_metadata(self, bead: str, keys: Iterable[str], *, actor: str = "") -> Any:
        """Remove top-level metadata keys (``bd`` refuses to combine this with ``--metadata``)."""
        args = ["update", bead]
        for key in keys:
            args += ["--unset-metadata", key]
        return self._bd.run(args, self._cwd, actor=actor, capture=True)

    def issue_delete(self, bead: str, *, actor: str = "") -> Any:
        """``bd delete --force``: permanent removal of one bead (its dependents are orphaned)."""
        return self._bd.run(["delete", bead, "--force"], self._cwd, actor=actor, capture=True)

    def comment_add_authored(self, bead: str, body: str, *, author: str, actor: str = "") -> Any:
        """Captured ``bd comments add`` crediting ``author`` (not the audit actor)."""
        return self._bd.run(
            ["comments", "add", bead, body, "--author", author],
            self._cwd,
            actor=actor,
            capture=True,
        )

    def comment_add_document(self, bead: str, body: str, *, author: str, actor: str = "") -> Any:
        """:meth:`comment_add_authored` with the text on stdin: a document can be longer than one
        argv string may be."""
        return self._bd.run(
            ["comments", "add", bead, "-f", "/dev/stdin", "--author", author],
            self._cwd,
            actor=actor,
            capture=True,
            text_input=body,
        )

    def dependency_add(
        self, source: str, target: str, type_: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        return self._bd.run(
            ["dep", "add", source, target, "-t", type_], self._cwd, actor=actor, capture=capture
        )

    def dependency_remove(
        self, source: str, target: str, *, actor: str = "", capture: bool = False
    ) -> Any:
        return self._bd.run(
            ["dep", "remove", source, target], self._cwd, actor=actor, capture=capture
        )

    def dependency_list(self, bead: str, *, direction: str, type_: str) -> Any:
        return self._bd.json(
            ["dep", "list", bead, "--direction", direction, "--type", type_], self._cwd
        )

    def swarm_list(self, *, strict: bool = False) -> Any:
        return swarm_list(self._bd, self._cwd, strict=strict)

    def swarm_status(self, epic: str, *, strict: bool = False) -> Any:
        if strict:
            return self._bd.json(["swarm", "status", epic], self._cwd, strict=True)
        return self._bd.json(["swarm", "status", epic], self._cwd)

    def comments(self, bead: str) -> Any:
        return self._bd.run(["comments", bead], self._cwd)

    def comment_rows(self, bead: str) -> Any:
        """``bd comments <bead> --json``'s rows, or ``None`` when the read failed."""
        return self._bd.json(["comments", bead], self._cwd)

    def comment_add(self, bead: str, body: str, *, actor: str = "") -> Any:
        return self._bd.run(["comments", "add", bead, body], self._cwd, actor=actor)

    def import_records(self, payload: str, *, actor: str = "") -> Any:
        return self._bd.run(
            ["import", "-", "--json"],
            self._cwd,
            actor=actor,
            capture=True,
            text_input=payload,
        )

    def create_report(
        self,
        title: str,
        issue_type: str,
        labels: str,
        *,
        description: str = "",
        actor: str = "",
        external_ref: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        """``bd create`` for one report bead.

        ``external_ref`` binds the bead to an external issue URL atomically with its birth;
        ``metadata`` (top-level key -> document) is written in the same create, through stdin like
        :meth:`issue_set_metadata_document`. Both are omitted for a born-native report."""
        args = ["--json", "create", title, "--type", issue_type, "-l", labels]
        if description:
            args += ["-d", description]
        if external_ref:
            args += ["--external-ref", external_ref]
        if metadata:
            args += ["--metadata", _STDIN_JSON]
            return self._bd.run(
                args,
                self._cwd,
                actor=actor,
                capture=True,
                text_input=json.dumps(dict(metadata), sort_keys=True),
            )
        return self._bd.run(args, self._cwd, actor=actor, capture=True)

    def find_duplicates(self, *, threshold: float, method: str) -> Any:
        return self._bd.json(
            ["find-duplicates", "--threshold", str(threshold), "--method", method], self._cwd
        )

    def github_pull_only(self, *, dry_run: bool = False, timeout: float | None = None) -> Any:
        """Captured ``bd github sync --pull-only --prefer-github`` (see
        :func:`github_pull_only_argv`); the caller's transport selects the store."""
        kwargs: dict[str, Any] = {"capture": True}
        if timeout is not None:
            kwargs["timeout"] = timeout
        return self._bd.run(github_pull_only_argv(dry_run=dry_run), self._cwd, **kwargs)

    def github_repull(self, numbers: Iterable[int], *, timeout: float | None = None) -> Any:
        """Captured ``bd github sync --pull-only --prefer-github --issues=<numbers>`` (see
        :func:`github_repull_argv`); the caller's transport selects the store."""
        kwargs: dict[str, Any] = {"capture": True}
        if timeout is not None:
            kwargs["timeout"] = timeout
        return self._bd.run(github_repull_argv(numbers), self._cwd, **kwargs)

    def working_set_diff(self) -> Any:
        """Captured ``bd diff HEAD WORKING --json``: the rows changed in the Dolt working set and
        not yet committed. Dirty: a JSON list of entries; clean: the plain text ``No changes
        between HEAD and WORKING`` (exit 0), which is not JSON."""
        return self._bd.run(_WORKING_SET_DIFF_ARGV, self._cwd, capture=True)

    def dolt_commit(self, message: str, *, actor: str = "") -> Any:
        """Captured ``bd dolt commit -m <message>``: commit the working set. ``Nothing to
        commit.`` is a success (exit 0), so callers re-read :meth:`working_set_diff`."""
        return self._bd.run(["dolt", "commit", "-m", message], self._cwd, actor=actor, capture=True)

    def public_snapshot_export(self, output: Path) -> Any:
        return self._bd.run(public_snapshot_argv(output), self._cwd)

    def database_ping(self, *, timeout: float = 20.0) -> Any:
        """Raw JSON process result for ``bd ping``: the hive database's reachability probe."""
        return self._bd.run(["ping", "--json"], self._cwd, capture=True, timeout=timeout)

    def merge_slot_create(self) -> Any:
        return self._bd.run(["merge-slot", "create"], self._cwd)

    def merge_slot_check(self) -> Any:
        return self._bd.run(["merge-slot", "check", "--json"], self._cwd, capture=True)

    def merge_slot_acquire(self, holder: str) -> Any:
        return self._bd.run(["merge-slot", "acquire", "--holder", holder], self._cwd)

    def merge_slot_release(self) -> Any:
        return self._bd.run(["merge-slot", "release"], self._cwd)
