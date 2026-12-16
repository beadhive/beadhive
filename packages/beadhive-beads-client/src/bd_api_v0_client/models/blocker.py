from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="Blocker")


@_attrs_define
class Blocker:
    """One live blocker named by a blocked-issue refusal.

    Attributes:
        id (str): The blocker: a local issue id, or the full `external:<project>:<capability>` reference.
        kind (str): `local` for an issue this database holds, which clears when it closes; `external` for an `external:`
            reference, which clears when the named project ships the capability. The set may grow; default-branch on unknown
            values.
        type_ (str | Unset): The blocking edge's dependency type (`blocks`, `waits-for`, `conditional-blocks`). ABSENT
            when the refusal did not report it, which is the case for an `external:` blocker.
    """

    id: str
    kind: str
    type_: str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        id = self.id

        kind = self.kind

        type_ = self.type_

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "id": id,
                "kind": kind,
            }
        )
        if type_ is not UNSET:
            field_dict["type"] = type_

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        id = d.pop("id")

        kind = d.pop("kind")

        type_ = d.pop("type", UNSET)

        blocker = cls(
            id=id,
            kind=kind,
            type_=type_,
        )

        blocker.additional_properties = d
        return blocker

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
