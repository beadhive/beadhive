from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define

T = TypeVar("T", bound="HeartbeatIssueRequest")


@_attrs_define
class HeartbeatIssueRequest:
    """
    Attributes:
        actor (str): The lease holder refreshing its lease, and the fence's subject. `ClaimRequest.actor`'s rules
            exactly: the server trims it, then refuses an empty result, anything longer than 256 BYTES (or 255 characters,
            the column's bound), and any control character including newline.
    """

    actor: str

    def to_dict(self) -> dict[str, Any]:
        actor = self.actor

        field_dict: dict[str, Any] = {}

        field_dict.update(
            {
                "actor": actor,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        actor = d.pop("actor")

        heartbeat_issue_request = cls(
            actor=actor,
        )

        return heartbeat_issue_request
