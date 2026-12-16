from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.issue_patch_body import IssuePatchBody


T = TypeVar("T", bound="UpdateIssueRequest")


@_attrs_define
class UpdateIssueRequest:
    """
    Attributes:
        actor (str): Who is editing the issue. `ClaimRequest.actor`'s rules exactly: the server trims it, then refuses
            an empty result, anything longer than 256 BYTES (the `maxLength` above counts characters — the byte limit is the
            binding one), and any control character including newline. The value reaches the history entry's attribution and
            the storage commit message, so an unvalidated newline would forge audit-trail lines.
        patch (IssuePatchBody): The fields to write. Every member is optional and PRESENCE is the signal: a member
            present is written, a member absent is untouched. An empty object is a `400` — a write that writes nothing is a
            client bug — except on `updateIssue` beside `claim: true`, where the claim is the write.

            This is a deliberate SUBSET of the fields an issue carries; the members it does not spell are future surface
            rather than oversights, and `updateIssue`'s own description says which and why.

            It now agrees with `ApplyPatchBody` on every member it publishes, and the two differ only in the SHAPE of two of
            them: `labels` is complete replacement here and an ordered add/remove/replace patch there, because that
            operation edits a set it did not compose. Everything else — down to the `metadata` algebra and the four nullable
            members — is one definition, so a caller cannot get a different answer for the same edit depending on which
            operation it sent.
        claim (bool | Unset): Claims the issue for `actor` in the same transaction as `patch`: `bd update <id> --claim`,
            served by the same role. The claim sets `assignee` to `actor` and `status` to `in_progress`, then the patch
            applies, so a `patch.assignee` or `patch.status` overrides the claim's value. Eligibility is `{id}:claim`'s: a
            claimable status, and unassigned, already held by `actor`, or held by a configured claim pool. Held by `actor`
            and `in_progress` already is an idempotent success. A refusal is `409 already_claimed` or `409 not_claimable`
            naming `claim`, and writes nothing — the patch included. With `claim: true` the `patch` may be empty. It must
            not be combined with `expected_assignee`, `expected_status` or `force_assignee_transfer`; a request that does is
            a `400` naming `claim`. The id resolves on both planes, so a wisp is claimable here (where `{id}:claim` answers
            it `404`); a wisp claim takes no lease. Advertised by the behavior token `issues.update.claim`. Default: False.
        expected_version (str | Unset): Requires the row's revision to equal this value before the patch. A miss refuses
            the WHOLE request with `409 precondition_failed` and writes nothing — `ApplyUpdateItem.expected_version`'s
            contract, on the operation that patches one row.

            The token is the `revision` this operation's own response carries, and the same one `GET /v0/beads/issues/{id}`
            publishes — which is where a first guarded write seeds itself, rather than from an unguarded one or from `POST
            /v0/beads/issues:batchApply`'s `ApplyItemResult.revision`. Compose the next expectation from the value the write
            ANSWERED with, never from one the client composed itself: the token is OPAQUE and compared for equality alone,
            so it has no predecessor a client can compute.

            IT IS A STRING, and it must be the `revision` string a response carried, verbatim. A JSON number — or any other
            type — is a `400` naming this member. The token spans the FULL 64-bit range, so a number would be rounded past
            2^53 by an IEEE-754-double parser and the guard would miss a row nothing else touched; a string round-trips
            exactly in every consumer.
        expected_status (str | Unset): Requires the issue's status to equal this value before the patch. A miss refuses
            the whole request with `409 precondition_failed`.

            Unlike `expected_version` this one is readable: `Issue.status` is on every read of this surface, so a caller can
            guard a status transition without any token at all.
        expected_assignee (str | Unset): Requires the issue's assignee to equal this value before the patch. A match
            AUTHORIZES the requested `patch.assignee` transfer: this compare-and-set replaces the ordinary anti-steal fence,
            so it must not be combined with `force_assignee_transfer`. A miss refuses the whole request with `409
            precondition_failed`.
        force_close_policy (bool | Unset): Bypasses ONLY close policy — the open-children refusal and the live blocker
            refusal — for a `patch.status` that crosses into the workspace's done category. It has no effect without such a
            status change, and it never bypasses validation, the preconditions above, or the assignee fence. Default: False.
        force_assignee_transfer (bool | Unset): Bypasses ONLY a genuine transfer away from a live foreign in-progress
            owner. Reasserting the exact current assignee is idempotent and needs no force. It requires `patch.assignee` — a
            request setting it without one is a `400` — and it must be false when `expected_assignee` is sent. Default:
            False.
        force_notes_overwrite (bool | Unset): Bypasses ONLY the refusal on a `patch.notes` that would replace existing
            non-empty notes with different non-empty content (an explicit clear is not fenced). It requires `patch.notes` —
            a request setting it without one is a `400` — and, UNLIKE `force_assignee_transfer`, it has no
            `expected_assignee` exemption: there is no compare-and-set that authorizes a notes overwrite, so combining the
            two is legal and each answers its own question. Default: False.
        allow_template (bool | Unset): The caller edits a template deliberately, so the template read-only refusal (`409
            template_read_only`) stands down for this request. `bd label` and `bd set-state` send it: they have always
            written to templates. It bypasses nothing else, and has no effect on an issue that is not a template. Advertised
            by the `issues.update.allowTemplate` capability token; a server that predates the member refuses it as an
            unknown parameter, and such a server never applies the template guard either. Default: False.
    """

    actor: str
    patch: IssuePatchBody
    claim: bool | Unset = False
    expected_version: str | Unset = UNSET
    expected_status: str | Unset = UNSET
    expected_assignee: str | Unset = UNSET
    force_close_policy: bool | Unset = False
    force_assignee_transfer: bool | Unset = False
    force_notes_overwrite: bool | Unset = False
    allow_template: bool | Unset = False

    def to_dict(self) -> dict[str, Any]:
        actor = self.actor

        patch = self.patch.to_dict()

        claim = self.claim

        expected_version = self.expected_version

        expected_status = self.expected_status

        expected_assignee = self.expected_assignee

        force_close_policy = self.force_close_policy

        force_assignee_transfer = self.force_assignee_transfer

        force_notes_overwrite = self.force_notes_overwrite

        allow_template = self.allow_template

        field_dict: dict[str, Any] = {}

        field_dict.update(
            {
                "actor": actor,
                "patch": patch,
            }
        )
        if claim is not UNSET:
            field_dict["claim"] = claim
        if expected_version is not UNSET:
            field_dict["expected_version"] = expected_version
        if expected_status is not UNSET:
            field_dict["expected_status"] = expected_status
        if expected_assignee is not UNSET:
            field_dict["expected_assignee"] = expected_assignee
        if force_close_policy is not UNSET:
            field_dict["force_close_policy"] = force_close_policy
        if force_assignee_transfer is not UNSET:
            field_dict["force_assignee_transfer"] = force_assignee_transfer
        if force_notes_overwrite is not UNSET:
            field_dict["force_notes_overwrite"] = force_notes_overwrite
        if allow_template is not UNSET:
            field_dict["allow_template"] = allow_template

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.issue_patch_body import IssuePatchBody  # noqa: PLC0415

        d = dict(src_dict)
        actor = d.pop("actor")

        patch = IssuePatchBody.from_dict(d.pop("patch"))

        claim = d.pop("claim", UNSET)

        expected_version = d.pop("expected_version", UNSET)

        expected_status = d.pop("expected_status", UNSET)

        expected_assignee = d.pop("expected_assignee", UNSET)

        force_close_policy = d.pop("force_close_policy", UNSET)

        force_assignee_transfer = d.pop("force_assignee_transfer", UNSET)

        force_notes_overwrite = d.pop("force_notes_overwrite", UNSET)

        allow_template = d.pop("allow_template", UNSET)

        update_issue_request = cls(
            actor=actor,
            patch=patch,
            claim=claim,
            expected_version=expected_version,
            expected_status=expected_status,
            expected_assignee=expected_assignee,
            force_close_policy=force_close_policy,
            force_assignee_transfer=force_assignee_transfer,
            force_notes_overwrite=force_notes_overwrite,
            allow_template=allow_template,
        )

        return update_issue_request
