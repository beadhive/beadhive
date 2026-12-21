from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define

T = TypeVar("T", bound="HeartbeatIssueResponse")


@_attrs_define
class HeartbeatIssueResponse:
    """
    Attributes:
        id (str): The issue whose lease was refreshed.
        holder (str): The lease holder after the refresh (the request's `actor`).
        heartbeat_at (datetime.datetime): The server clock, in UTC, the refresh stamped on the lease.
        lease_expires_at (datetime.datetime): `heartbeat_at` plus the server's lease TTL: the deadline the next
            heartbeat must beat before a reclaim may revert the claim.
        rearmed (bool): True when the actor held the claim but no lease row existed for it (a claim hand-doled through
            `updateIssue`), so the heartbeat granted a fresh lease instead of refreshing one. A re-arm is recorded as a
            mutation of the issue: its `revision` is reminted, `updated_at` moves and an event is recorded, so re-read the
            issue before a guarded write. False for every refresh, which writes only the lease.
    """

    id: str
    holder: str
    heartbeat_at: datetime.datetime
    lease_expires_at: datetime.datetime
    rearmed: bool

    def to_dict(self) -> dict[str, Any]:
        id = self.id

        holder = self.holder

        heartbeat_at = self.heartbeat_at.isoformat()

        lease_expires_at = self.lease_expires_at.isoformat()

        rearmed = self.rearmed

        field_dict: dict[str, Any] = {}

        field_dict.update(
            {
                "id": id,
                "holder": holder,
                "heartbeat_at": heartbeat_at,
                "lease_expires_at": lease_expires_at,
                "rearmed": rearmed,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = d.pop("id")

        holder = d.pop("holder")

        heartbeat_at = datetime.datetime.fromisoformat(d.pop("heartbeat_at"))

        lease_expires_at = datetime.datetime.fromisoformat(d.pop("lease_expires_at"))

        rearmed = d.pop("rearmed")

        heartbeat_issue_response = cls(
            id=id,
            holder=holder,
            heartbeat_at=heartbeat_at,
            lease_expires_at=lease_expires_at,
            rearmed=rearmed,
        )

        return heartbeat_issue_response
