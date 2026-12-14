from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define

from ..types import UNSET, Unset

T = TypeVar("T", bound="ReclaimIssuesRequest")


@_attrs_define
class ReclaimIssuesRequest:
    """One sweep of stale leases. Every member but `actor` is optional, and every scope member NARROWS the sweep; see the
    operation.

    `additionalProperties: false`, so an unknown member is a `400` naming the member — a narrowing term this server
    silently ignored would widen what is reverted.

        Attributes:
            actor (str): Who ran the sweep. REQUIRED: each reverted row's recovery event and history entry are attributed to
                it. Validated by the same rules as the claim's `actor`.
            older_than_seconds (float | Unset): The grace window past a lease's own expiry, in seconds (fractions allowed):
                only a lease that expired more than this long ago is eligible. Absent means `0`, every currently expired lease.
                A negative value is refused.
            ids (list[str] | Unset): Only these issues are eligible. An id that is not currently a stale lease is absent
                from the answer rather than refused. The cap is on the REQUEST, counted before deduplication. A blank entry is
                refused.
            assignees (list[str] | Unset): Only leases held by one of these owners are eligible.
            labels (list[str] | Unset): Only issues carrying ALL of these labels are eligible.
            labels_any (list[str] | Unset): Only issues carrying AT LEAST ONE of these labels are eligible.
            exclude_labels (list[str] | Unset): An issue carrying ANY of these labels is never eligible.
            any_replica (bool | Unset): Also revert leases another replica granted. The one member that WIDENS the sweep;
                see the operation. Absent means `false`.
    """

    actor: str
    older_than_seconds: float | Unset = UNSET
    ids: list[str] | Unset = UNSET
    assignees: list[str] | Unset = UNSET
    labels: list[str] | Unset = UNSET
    labels_any: list[str] | Unset = UNSET
    exclude_labels: list[str] | Unset = UNSET
    any_replica: bool | Unset = UNSET

    def to_dict(self) -> dict[str, Any]:
        actor = self.actor

        older_than_seconds = self.older_than_seconds

        ids: list[str] | Unset = UNSET
        if not isinstance(self.ids, Unset):
            ids = self.ids

        assignees: list[str] | Unset = UNSET
        if not isinstance(self.assignees, Unset):
            assignees = self.assignees

        labels: list[str] | Unset = UNSET
        if not isinstance(self.labels, Unset):
            labels = self.labels

        labels_any: list[str] | Unset = UNSET
        if not isinstance(self.labels_any, Unset):
            labels_any = self.labels_any

        exclude_labels: list[str] | Unset = UNSET
        if not isinstance(self.exclude_labels, Unset):
            exclude_labels = self.exclude_labels

        any_replica = self.any_replica

        field_dict: dict[str, Any] = {}

        field_dict.update(
            {
                "actor": actor,
            }
        )
        if older_than_seconds is not UNSET:
            field_dict["older_than_seconds"] = older_than_seconds
        if ids is not UNSET:
            field_dict["ids"] = ids
        if assignees is not UNSET:
            field_dict["assignees"] = assignees
        if labels is not UNSET:
            field_dict["labels"] = labels
        if labels_any is not UNSET:
            field_dict["labels_any"] = labels_any
        if exclude_labels is not UNSET:
            field_dict["exclude_labels"] = exclude_labels
        if any_replica is not UNSET:
            field_dict["any_replica"] = any_replica

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        actor = d.pop("actor")

        older_than_seconds = d.pop("older_than_seconds", UNSET)

        ids = cast(list[str], d.pop("ids", UNSET))

        assignees = cast(list[str], d.pop("assignees", UNSET))

        labels = cast(list[str], d.pop("labels", UNSET))

        labels_any = cast(list[str], d.pop("labels_any", UNSET))

        exclude_labels = cast(list[str], d.pop("exclude_labels", UNSET))

        any_replica = d.pop("any_replica", UNSET)

        reclaim_issues_request = cls(
            actor=actor,
            older_than_seconds=older_than_seconds,
            ids=ids,
            assignees=assignees,
            labels=labels,
            labels_any=labels_any,
            exclude_labels=exclude_labels,
            any_replica=any_replica,
        )

        return reclaim_issues_request
