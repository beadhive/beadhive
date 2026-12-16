from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="IssueDetailsGatedByItem")


@_attrs_define
class IssueDetailsGatedByItem:
    """
    Attributes:
        id (str | Unset): The gate issue's id; close it with `bd gate resolve`.
        type_ (str | Unset): The gate's await condition (human, timer, gh:run, gh:pr, bead), or `gate` when it carries
            none.
        reason (str | Unset): The reason recorded when the gate was created, if any.
    """

    id: str | Unset = UNSET
    type_: str | Unset = UNSET
    reason: str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = self.id

        type_ = self.type_

        reason = self.reason

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if id is not UNSET:
            field_dict["id"] = id
        if type_ is not UNSET:
            field_dict["type"] = type_
        if reason is not UNSET:
            field_dict["reason"] = reason

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = d.pop("id", UNSET)

        type_ = d.pop("type", UNSET)

        reason = d.pop("reason", UNSET)

        issue_details_gated_by_item = cls(
            id=id,
            type_=type_,
            reason=reason,
        )

        issue_details_gated_by_item.additional_properties = d
        return issue_details_gated_by_item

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
