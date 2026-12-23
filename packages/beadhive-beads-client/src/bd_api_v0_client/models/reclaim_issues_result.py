from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.reclaimed_lease import ReclaimedLease


T = TypeVar("T", bound="ReclaimIssuesResult")


@_attrs_define
class ReclaimIssuesResult:
    """Every row the sweep reverted, in the order the sweep found them.

    Attributes:
        reclaimed (list[ReclaimedLease]): One entry per reverted row. Empty array (never null) when nothing was stale in
            scope.
    """

    reclaimed: list[ReclaimedLease]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        reclaimed = []
        for reclaimed_item_data in self.reclaimed:
            reclaimed_item = reclaimed_item_data.to_dict()
            reclaimed.append(reclaimed_item)

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "reclaimed": reclaimed,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.reclaimed_lease import ReclaimedLease  # noqa: PLC0415

        d = dict(src_dict)
        reclaimed = []
        _reclaimed = d.pop("reclaimed")
        for reclaimed_item_data in _reclaimed:
            reclaimed_item = ReclaimedLease.from_dict(reclaimed_item_data)

            reclaimed.append(reclaimed_item)

        reclaim_issues_result = cls(
            reclaimed=reclaimed,
        )

        reclaim_issues_result.additional_properties = d
        return reclaim_issues_result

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
