from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.blocked_issue import BlockedIssue


T = TypeVar("T", bound="BlockedPage")


@_attrs_define
class BlockedPage:
    """
    Attributes:
        items (list[BlockedIssue]): Empty array (never null) when nothing is blocked.
        has_more (bool): Always false in v0: this operation takes no limit, so the listing is never truncated. Present
            so that adding a bound later is additive.
    """

    items: list[BlockedIssue]
    has_more: bool
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        items = []
        for items_item_data in self.items:
            items_item = items_item_data.to_dict()
            items.append(items_item)

        has_more = self.has_more

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "items": items,
                "has_more": has_more,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.blocked_issue import BlockedIssue  # noqa: PLC0415

        d = dict(src_dict)
        items = []
        _items = d.pop("items")
        for items_item_data in _items:
            items_item = BlockedIssue.from_dict(items_item_data)

            items.append(items_item)

        has_more = d.pop("has_more")

        blocked_page = cls(
            items=items,
            has_more=has_more,
        )

        blocked_page.additional_properties = d
        return blocked_page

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
