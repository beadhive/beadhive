from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="ReclaimedLease")


@_attrs_define
class ReclaimedLease:
    """One row a lease sweep reverted.

    Attributes:
        id (str): The reverted issue's id.
        previous_owner (str): The assignee the stale lease was taken from; empty when the row carried none.
        revision (str): The row's NEW revision, minted by the revert: the optimistic-concurrency token a guarded write
            after the reclaim needs. A decimal string, like every `revision` on this surface.
    """

    id: str
    previous_owner: str
    revision: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = self.id

        previous_owner = self.previous_owner

        revision = self.revision

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "id": id,
                "previous_owner": previous_owner,
                "revision": revision,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = d.pop("id")

        previous_owner = d.pop("previous_owner")

        revision = d.pop("revision")

        reclaimed_lease = cls(
            id=id,
            previous_owner=previous_owner,
            revision=revision,
        )

        reclaimed_lease.additional_properties = d
        return reclaimed_lease

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
